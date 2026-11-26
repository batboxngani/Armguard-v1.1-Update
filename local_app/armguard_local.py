"""
ARMGUARD Local App
==================
Desktop client for the ARMGUARD server. It records Withdrawals / Returns and sends them
to the server's database. When the server can't be reached, transactions are saved in a
local SQLite database (local_data.sqlite3) and pushed automatically once the server is
back. The server re-checks every transaction with exactly the same rules as the web app.

Security of the connection
--------------------------
* API key — issued in Django Admin (Local App clients). Stored on this PC encrypted with
  Windows DPAPI, so it can only be read by the same Windows user on this PC.
* App hash — SHA-256 of this program file, sent with every request. The server only
  accepts hashes approved in Django Admin, so a modified copy is refused.
* MAC address — this PC's MAC must be on the client's allow-list in Django Admin.
* Every request is signed (HMAC-SHA256) with a timestamp and one-time nonce, so a
  captured request can't be replayed or altered. Use an https:// server URL in production.
* The app's own page listens on 127.0.0.1 only and is locked with a local PIN.

Run:  python armguard_local.py        (opens http://127.0.0.1:8765 in your browser)
Uses only the Python standard library.
"""
import base64
import ctypes
import hashlib
import hmac
import html
import json
import os
import secrets
import sqlite3
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

APP_VERSION = '1.2.0'
FROZEN = getattr(sys, 'frozen', False)          # True when running the installed .exe
HERE = os.path.dirname(sys.executable if FROZEN else os.path.abspath(__file__))
# Installed apps can't write next to the program, so data lives in the user's profile:
#   %LOCALAPPDATA%\ARMGUARD Local\local_data.sqlite3
DATA_DIR = os.path.join(os.environ.get('LOCALAPPDATA') or os.path.expanduser('~'), 'ARMGUARD Local')
os.makedirs(DATA_DIR, exist_ok=True)
DB_PATH = os.path.join(DATA_DIR, 'local_data.sqlite3')
_OLD_DB = os.path.join(HERE, 'local_data.sqlite3')
if not os.path.exists(DB_PATH) and os.path.exists(_OLD_DB):
    import shutil as _sh
    _sh.copy2(_OLD_DB, DB_PATH)   # keep data from the un-installed version
PORT = int(os.environ.get('ARMGUARD_LOCAL_PORT', '8765'))
SYNC_INTERVAL = 15          # seconds between sync attempts
LOOKUP_REFRESH = 120        # seconds between reference-data refreshes while online


# ── App hash & MAC ──────────────────────────────────────────────────────────────
def app_hash():
    # Installed: fingerprint of ArmGuardLocal.exe.  Script: fingerprint of this .py file.
    with open(sys.executable if FROZEN else os.path.abspath(__file__), 'rb') as f:
        return hashlib.sha256(f.read()).hexdigest()


def mac_address():
    n = uuid.getnode()
    return ':'.join(f'{(n >> s) & 0xff:02X}' for s in range(40, -1, -8))


APP_HASH = app_hash()
MAC = mac_address()


# ── Windows DPAPI (protect the API key at rest) ─────────────────────────────────
class _Blob(ctypes.Structure):
    _fields_ = [('cbData', ctypes.c_uint32), ('pbData', ctypes.POINTER(ctypes.c_char))]


def _dpapi(data, protect):
    if os.name != 'nt':
        return data  # non-Windows fallback (development only)
    crypt32, kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
    buf = ctypes.create_string_buffer(data, len(data))
    src = _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out = _Blob()
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    if not fn(ctypes.byref(src), None, None, None, None, 0x1, ctypes.byref(out)):
        raise OSError('Windows could not protect/unprotect the API key.')
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(out.pbData)


def protect(text):
    return base64.b64encode(_dpapi(text.encode('utf-8'), True)).decode('ascii')


def unprotect(blob):
    return _dpapi(base64.b64decode(blob), False).decode('utf-8') if blob else ''


# ── Local database ──────────────────────────────────────────────────────────────
_db_lock = threading.Lock()


def db():
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    return con


def init_db():
    with _db_lock, db() as con:
        con.executescript('''
        CREATE TABLE IF NOT EXISTS settings (k TEXT PRIMARY KEY, v TEXT);
        CREATE TABLE IF NOT EXISTS lookups  (k TEXT PRIMARY KEY, v TEXT, updated_at TEXT);
        CREATE TABLE IF NOT EXISTS outbox (
            client_uuid TEXT PRIMARY KEY,
            created_at  TEXT NOT NULL,
            operator    TEXT,
            fields      TEXT NOT NULL,
            summary     TEXT,
            status      TEXT NOT NULL DEFAULT 'pending',   -- pending | accepted | rejected
            server_txn  INTEGER,
            error       TEXT,
            synced_at   TEXT
        );
        ''')


def get_setting(k, default=''):
    with db() as con:
        r = con.execute('SELECT v FROM settings WHERE k=?', (k,)).fetchone()
    return r['v'] if r else default


def set_setting(k, v):
    with _db_lock, db() as con:
        con.execute('INSERT INTO settings(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v', (k, v))


def get_lookups():
    with db() as con:
        r = con.execute("SELECT v, updated_at FROM lookups WHERE k='all'").fetchone()
    return (json.loads(r['v']), r['updated_at']) if r else ({}, None)


def save_lookups(data):
    with _db_lock, db() as con:
        con.execute("INSERT INTO lookups(k,v,updated_at) VALUES('all',?,?) "
                    "ON CONFLICT(k) DO UPDATE SET v=excluded.v, updated_at=excluded.updated_at",
                    (json.dumps(data), now_iso()))


def now_iso():
    return datetime.now(timezone.utc).isoformat()


# ── PIN (locks this app's page) ─────────────────────────────────────────────────
def _pin_hash(pin, salt):
    return hashlib.pbkdf2_hmac('sha256', pin.encode(), bytes.fromhex(salt), 200_000).hex()


def pin_is_set():
    return bool(get_setting('pin_hash'))


def set_pin(pin):
    salt = secrets.token_hex(16)
    set_setting('pin_salt', salt)
    set_setting('pin_hash', _pin_hash(pin, salt))


def check_pin(pin):
    return hmac.compare_digest(_pin_hash(pin, get_setting('pin_salt')), get_setting('pin_hash'))


# ── Signed requests to the server ───────────────────────────────────────────────
class ServerError(Exception):
    pass


def server_request(method, path, payload=None, timeout=10):
    base = get_setting('server_url').rstrip('/')
    key = unprotect(get_setting('api_key_enc'))
    if not base or not key:
        raise ServerError('Server URL or API key not set (Settings).')
    full_path = '/api/local/v1/' + path.lstrip('/')
    body = json.dumps(payload).encode('utf-8') if payload is not None else b''
    ts, nonce = str(int(time.time())), str(uuid.uuid4())
    msg = '\n'.join([method, full_path, ts, nonce, hashlib.sha256(body).hexdigest(), APP_HASH, MAC])
    sig = hmac.new(key.encode(), msg.encode(), hashlib.sha256).hexdigest()
    req = urllib.request.Request(base + full_path, data=body if method == 'POST' else None, method=method)
    for h, v in {'X-ArmGuard-Key': key, 'X-ArmGuard-App-Hash': APP_HASH, 'X-ArmGuard-MAC': MAC,
                 'X-ArmGuard-Timestamp': ts, 'X-ArmGuard-Nonce': nonce, 'X-ArmGuard-Signature': sig,
                 'Content-Type': 'application/json', 'User-Agent': f'ArmGuardLocal/{APP_VERSION}'}.items():
        req.add_header(h, v)
    ctx = None
    cafile = get_setting('ca_file')
    if base.startswith('https://'):
        ctx = ssl.create_default_context(cafile=cafile or None)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
            return json.loads(r.read() or b'{}')
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read()).get('error', '')
        except Exception:
            detail = ''
        raise ServerError(f'Server refused the request ({e.code}): {detail or e.reason}')
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise ConnectionError(str(getattr(e, 'reason', e)))


# ── Sync worker ─────────────────────────────────────────────────────────────────
STATE = {'online': False, 'last_error': '', 'last_sync': None, 'last_lookup': 0}
_sync_now = threading.Event()


def sync_once():
    try:
        server_request('GET', 'ping/')
    except ConnectionError as e:
        STATE.update(online=False, last_error=f'Server offline: {e}')
        return
    except ServerError as e:
        STATE.update(online=False, last_error=str(e))
        return
    STATE.update(online=True, last_error='')

    with db() as con:
        rows = con.execute("SELECT * FROM outbox WHERE status='pending' ORDER BY created_at LIMIT 100").fetchall()
    if rows:
        batch = [{'client_uuid': r['client_uuid'], 'created_at': r['created_at'], 'operator': r['operator'],
                  'fields': json.loads(r['fields']),
                  'notes_suffix': f"[Recorded offline on Local App {r['created_at'][:19]} UTC]"}
                 for r in rows]
        try:
            res = server_request('POST', 'sync/', {'transactions': batch}, timeout=60)
        except (ConnectionError, ServerError) as e:
            STATE.update(online=not isinstance(e, ConnectionError), last_error=str(e))
            return
        with _db_lock, db() as con:
            for r in res.get('results', []):
                con.execute('UPDATE outbox SET status=?, server_txn=?, error=?, synced_at=? WHERE client_uuid=?',
                            (r.get('status'), r.get('transaction_id'), r.get('error', ''), now_iso(),
                             r.get('client_uuid')))
        STATE['last_sync'] = now_iso()
        STATE['last_lookup'] = 0  # stock changed — refresh reference data

    if time.time() - STATE['last_lookup'] > LOOKUP_REFRESH:
        try:
            save_lookups(server_request('GET', 'lookups/', timeout=30))
            STATE['last_lookup'] = time.time()
        except (ConnectionError, ServerError) as e:
            STATE['last_error'] = str(e)


def sync_loop():
    while True:
        try:
            sync_once()
        except Exception as e:  # never let the worker die
            STATE['last_error'] = f'Sync error: {e}'
        _sync_now.wait(SYNC_INTERVAL)
        _sync_now.clear()


# ── Offline view of what is issued (server data + pending local changes) ────────
def effective_state():
    data, updated = get_lookups()
    pistols = {p['id']: dict(p) for p in data.get('pistols', [])}
    rifles = {r['id']: dict(r) for r in data.get('rifles', [])}
    people = {p['id']: dict(p) for p in data.get('personnel', [])}
    with db() as con:
        pend = con.execute("SELECT fields FROM outbox WHERE status='pending' ORDER BY created_at").fetchall()
    for row in pend:
        f = json.loads(row['fields'])
        pid, w = f.get('personnel'), f.get('transaction_type') == 'Withdrawal'
        for kind, table in (('pistol', pistols), ('rifle', rifles)):
            iid = f.get(kind)
            if iid and iid in table:
                table[iid]['status'] = 'Issued' if w else 'Available'
                table[iid]['issued_to'] = pid if w else None
                if pid in people:
                    people[pid][f'{kind}_issued'] = iid if w else None
    return data, updated, people, pistols, rifles


def local_validate(f, people, pistols, rifles):
    """Quick offline checks. The server repeats ALL rules when the transaction syncs."""
    errs = []
    p = people.get(f.get('personnel'))
    if not p:
        errs.append('Select a personnel.')
    if not f.get('pistol') and not f.get('rifle'):
        errs.append('Select at least one firearm.')
    if f.get('transaction_type') == 'Withdrawal':
        if p and p.get('status') != 'Active':
            errs.append('Inactive personnel cannot withdraw.')
        for kind, table in (('pistol', pistols), ('rifle', rifles)):
            iid = f.get(kind)
            if not iid:
                continue
            it = table.get(iid, {})
            if it.get('status') != 'Available':
                errs.append(f'{kind.title()} {iid} is not available ({it.get("status")}).')
            elif it.get('condition') and it.get('condition') != 'Serviceable':
                errs.append(f'{kind.title()} {iid} is {it.get("condition")}.')
            if p and p.get(f'{kind}_issued'):
                errs.append(f'Personnel already has a {kind} issued.')
        if not f.get('purpose'):
            errs.append('Select a purpose.')
        if f.get('issuance_type', '').startswith('TR') and not f.get('return_by'):
            errs.append('Return deadline is required for TR.')
    else:
        for kind, table in (('pistol', pistols), ('rifle', rifles)):
            iid = f.get(kind)
            if iid and table.get(iid, {}).get('issued_to') != f.get('personnel'):
                errs.append(f'{kind.title()} {iid} is not issued to this personnel.')
    return errs


# ── Web UI (127.0.0.1 only) — styled like the ARMGUARD server ─────────────────
SESSION_TOKEN = secrets.token_urlsafe(24)
CSRF = secrets.token_urlsafe(24)
FORM_JS = r"""/* ARMGUARD Local — form behaviour (mirrors the server's transaction_form.js).
 * Data comes from window.AGL (embedded by the page): the cached server lookups
 * plus pending local changes, so it works offline.
 */
(function () {
  'use strict';
  var D = window.AGL || {};
  var $ = function (s) { return document.querySelector(s); };
  var byName = function (n) { return document.querySelector('[name="' + n + '"]'); };
  function idx(list) { var m = {}; (list || []).forEach(function (x) { m[x.id] = x; }); return m; }
  var people = idx(D.personnel), pistols = idx(D.pistols), rifles = idx(D.rifles);
  var mags = D.magazines || [], ammo = D.ammunition || [];
  var pcfgAll = D.purpose_config || {};

  function esc(s) { var d = document.createElement('div'); d.textContent = s == null ? '' : String(s); return d.innerHTML; }
  function isReturn() { return byName('transaction_type').value === 'Return'; }

  function banner(id, kind, html) {
    var el = document.getElementById(id);
    if (!el) { return; }
    if (!kind) { el.style.display = 'none'; el.innerHTML = ''; return; }
    el.className = 'banner ' + kind; el.innerHTML = html; el.style.display = '';
  }

  /* ── searchable selects (same behaviour as the web form) ─────────────── */
  function searchable(sel, ph) {
    if (!sel || sel.dataset.ss) { return; }
    sel.dataset.ss = '1';
    var wrap = document.createElement('div'); wrap.className = 'ss-wrap';
    var inp = document.createElement('input'); inp.className = 'ss-input'; inp.placeholder = ph; inp.autocomplete = 'off';
    var clr = document.createElement('button'); clr.type = 'button'; clr.className = 'ss-clear'; clr.innerHTML = '&times;';
    var list = document.createElement('div'); list.className = 'ss-list';
    sel.parentNode.insertBefore(wrap, sel); wrap.appendChild(inp); wrap.appendChild(clr); wrap.appendChild(list); wrap.appendChild(sel);
    sel.style.display = 'none';
    var matches = [], act = 0;
    function opts() { return Array.prototype.filter.call(sel.options, function (o) { return o.value; }); }
    function cur() { var o = sel.options[sel.selectedIndex]; return o && o.value ? o.text.trim() : ''; }
    function sync() { if (document.activeElement !== inp) { inp.value = cur(); } clr.style.display = sel.value ? '' : 'none'; }
    function render() {
      var w = inp.value === cur() ? [] : inp.value.toLowerCase().trim().split(/\s+/).filter(Boolean);
      matches = opts().filter(function (o) { var t = o.text.toLowerCase(); return w.every(function (x) { return t.indexOf(x) > -1; }); });
      var h = '<div class="ss-count">' + matches.length + ' of ' + opts().length + ' — type to search</div>';
      if (!matches.length) { h += '<div class="ss-empty">No match.</div>'; }
      matches.slice(0, 200).forEach(function (o, i) {
        var t = esc(o.text.trim());
        w.forEach(function (x) { t = t.replace(new RegExp('(' + x.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + ')', 'ig'), '<mark>$1</mark>'); });
        h += '<div class="ss-opt' + (i === act ? ' active' : '') + '" data-i="' + i + '">' + t + '</div>';
      });
      list.innerHTML = h;
    }
    function pick(o) { var ch = sel.value !== (o ? o.value : ''); sel.value = o ? o.value : ''; list.classList.remove('open'); sync(); if (ch) { sel.dispatchEvent(new Event('change')); } }
    inp.addEventListener('focus', function () { inp.select(); act = 0; render(); list.classList.add('open'); });
    inp.addEventListener('input', function () { act = 0; render(); list.classList.add('open'); });
    inp.addEventListener('keydown', function (e) {
      if (e.key === 'ArrowDown') { e.preventDefault(); act = Math.min(act + 1, matches.length - 1); render(); }
      else if (e.key === 'ArrowUp') { e.preventDefault(); act = Math.max(act - 1, 0); render(); }
      else if (e.key === 'Enter') { e.preventDefault(); if (matches[act]) { pick(matches[act]); } }
      else if (e.key === 'Escape') { list.classList.remove('open'); inp.blur(); }
    });
    list.addEventListener('mousedown', function (e) { var el = e.target.closest('.ss-opt'); if (el) { e.preventDefault(); pick(matches[+el.dataset.i]); } });
    inp.addEventListener('blur', function () { setTimeout(function () { list.classList.remove('open'); sync(); }, 120); });
    clr.addEventListener('click', function () { pick(null); });
    sel.addEventListener('change', sync);
    sel._ssSync = sync;
    sync();
  }
  function setSel(name, v) {
    var el = byName(name); if (!el) { return; }
    var ch = el.value !== String(v || '');
    el.value = v == null ? '' : String(v);
    if (el._ssSync) { el._ssSync(); }
    if (ch) { el.dispatchEvent(new Event('change')); }
  }
  function setVal(name, v) { var el = byName(name); if (el) { el.value = v == null ? '' : v; } }
  function setChk(name, v) { var el = byName(name); if (el) { el.checked = !!v; } }

  /* ── magazine / ammo options filtered by weapon model ────────────────── */
  function fillPools(kind) {
    var arm = (kind === 'pistol' ? pistols : rifles)[byName(kind).value];
    var model = arm ? arm.model : '';
    var magSel = byName(kind + '_magazine'), ammoSel = byName(kind + '_ammunition');
    var keepM = magSel.value, keepA = ammoSel.value;
    var mc = D.mag_compat || {}, ac = D.ammo_compat || {};
    var mlist = mags.filter(function (m) {
      if (m.weapon_type !== (kind === 'pistol' ? 'Pistol' : 'Rifle')) { return false; }
      return !model || !mc[m.type] || mc[m.type].indexOf(model) > -1;
    });
    var alist = ammo.filter(function (a) { return !model || !ac[a.type] || ac[a.type].indexOf(model) > -1; });
    magSel.innerHTML = '<option value="">— none —</option>' + mlist.map(function (m) {
      return '<option value="' + m.id + '">' + esc(m.label) + ' — ' + m.quantity + ' in stock</option>'; }).join('');
    ammoSel.innerHTML = '<option value="">— none —</option>' + alist.map(function (a) {
      return '<option value="' + a.id + '">' + esc(a.label) + ' — ' + a.quantity + ' rds</option>'; }).join('');
    magSel.value = keepM; ammoSel.value = keepA;
    if (!magSel.value && mlist.length === 1 && model) { magSel.value = mlist[0].id; }
    if (!ammoSel.value && alist.length === 1 && model) { ammoSel.value = alist[0].id; }
  }

  /* ── purpose defaults (auto-fill quantities like the server) ─────────── */
  function applyPurpose() {
    if (isReturn()) { return; }
    var cfg = pcfgAll[byName('purpose').value] || {};
    $('#other-wrap').style.display = cfg.is_others_type ? '' : 'none';
    $('#pistol-col').style.display = cfg.pistol === false ? 'none' : '';
    $('#rifle-col').style.display = cfg.rifle === false ? 'none' : '';
    if (cfg.pistol === false) { setSel('pistol', ''); }
    if (cfg.rifle === false) { setSel('rifle', ''); }
    if (byName('pistol').value) {
      if (!byName('pistol_magazine_quantity').value && cfg.pistol_mag_qty) { setVal('pistol_magazine_quantity', cfg.pistol_mag_qty); }
      if (!byName('pistol_ammunition_quantity').value && cfg.pistol_ammo_qty) { setVal('pistol_ammunition_quantity', cfg.pistol_ammo_qty); }
      if (cfg.auto_accessories) { setChk('include_pistol_holster', cfg.holster_qty > 0); setChk('include_magazine_pouch', cfg.mag_pouch_qty > 0); }
    }
    if (byName('rifle').value) {
      var r = rifles[byName('rifle').value] || {};
      var q = (r.model || '').indexOf('M14') > -1 ? cfg.rifle_short_mag_qty : cfg.rifle_long_mag_qty;
      if (!byName('rifle_magazine_quantity').value && q) { setVal('rifle_magazine_quantity', q); }
      if (!byName('rifle_ammunition_quantity').value && cfg.rifle_ammo_qty) { setVal('rifle_ammunition_quantity', cfg.rifle_ammo_qty); }
      setChk('include_rifle_sling', cfg.rifle_sling_qty > 0);
      setChk('include_bandoleer', cfg.bandoleer_qty > 0);
    }
  }

  function clearWeapon(kind) {
    ['_magazine', '_magazine_quantity', '_ammunition', '_ammunition_quantity'].forEach(function (s) { setVal(kind + s, ''); });
    (kind === 'pistol' ? ['include_pistol_holster', 'include_magazine_pouch'] : ['include_rifle_sling', 'include_bandoleer'])
      .forEach(function (n) { setChk(n, false); });
  }

  /* ── personnel status + Return auto-fill ─────────────────────────────── */
  function onPersonnel() {
    var p = people[byName('personnel').value];
    if (!p) { banner('personnel-banner', null); $('#both-hint').style.display = 'none'; return; }
    var lines = [];
    if (isReturn()) {
      var o = p.open || {};
      if (!p.pistol_issued && !p.rifle_issued) { banner('personnel-banner', 'warn', 'No firearms currently issued to this personnel.'); }
      else {
        if (p.pistol_issued) { lines.push('<b>Pistol:</b> ' + esc((pistols[p.pistol_issued] || {}).label || p.pistol_issued)); }
        if (p.rifle_issued) { lines.push('<b>Rifle:</b> ' + esc((rifles[p.rifle_issued] || {}).label || p.rifle_issued)); }
        if (o.pistol_magazine_quantity) { lines.push('Pistol magazine ×' + o.pistol_magazine_quantity); }
        if (o.rifle_magazine_quantity) { lines.push('Rifle magazine ×' + o.rifle_magazine_quantity); }
        if (o.pistol_ammunition_quantity) { lines.push('Pistol ammo ' + o.pistol_ammunition_quantity + ' rds'); }
        if (o.rifle_ammunition_quantity) { lines.push('Rifle ammo ' + o.rifle_ammunition_quantity + ' rds'); }
        banner('personnel-banner', 'info', '<b>Currently issued:</b><br>' + lines.join('<br>'));
      }
      setSel('pistol', p.pistol_issued || ''); setSel('rifle', p.rifle_issued || '');
      fillReturn('pistol'); fillReturn('rifle');
      $('#both-hint').style.display = (p.pistol_issued && p.rifle_issued) ? '' : 'none';
    } else {
      $('#both-hint').style.display = 'none';
      if (p.status !== 'Active') { lines.push('<b class="t-red">Inactive</b> — cannot withdraw'); }
      lines.push(p.pistol_issued ? '<b class="t-red">Pistol already issued:</b> ' + esc(p.pistol_issued) + ' — cannot withdraw another'
                                 : '<b class="t-green">No pistol issued</b> — allowed to withdraw');
      lines.push(p.rifle_issued ? '<b class="t-red">Rifle already issued:</b> ' + esc(p.rifle_issued) + ' — cannot withdraw another'
                                : '<b class="t-green">No rifle issued</b> — allowed to withdraw');
      banner('personnel-banner', (p.pistol_issued || p.rifle_issued || p.status !== 'Active') ? 'warn' : 'ok', lines.join('<br>'));
    }
  }
  function fillReturn(kind) {
    var p = people[byName('personnel').value]; if (!p || !isReturn()) { return; }
    if (!byName(kind).value) { clearWeapon(kind); return; }
    var o = p.open || {};
    fillPools(kind);
    setVal(kind + '_magazine', o[kind + '_magazine'] || ''); setVal(kind + '_magazine_quantity', o[kind + '_magazine_quantity'] || '');
    setVal(kind + '_ammunition', o[kind + '_ammunition'] || ''); setVal(kind + '_ammunition_quantity', o[kind + '_ammunition_quantity'] || '');
    if (kind === 'pistol') { setChk('include_pistol_holster', o.pistol_holster); setChk('include_magazine_pouch', o.magazine_pouch); }
    else { setChk('include_rifle_sling', o.rifle_sling); setChk('include_bandoleer', o.bandoleer); }
  }

  function onWeapon(kind) {
    var id = byName(kind).value, it = (kind === 'pistol' ? pistols : rifles)[id], pid = byName('personnel').value;
    fillPools(kind);
    if (!id) { banner(kind + '-banner', null); clearWeapon(kind); return; }
    var lbl = esc(it.label);
    if (isReturn()) {
      if (it.status === 'Issued' && it.issued_to === pid) { banner(kind + '-banner', 'ok', '<b>Issued to this personnel</b> — ' + lbl + ' — ready to return'); }
      else if (it.status === 'Issued') { banner(kind + '-banner', 'warn', lbl + ' is issued to a <b>different personnel</b> — cannot return here'); }
      else { banner(kind + '-banner', 'err', '<b>Not currently issued</b> — ' + lbl + ' cannot be returned'); }
      fillReturn(kind);
    } else {
      if (it.status !== 'Available') { banner(kind + '-banner', 'err', lbl + ' — status: <b>' + esc(it.status) + '</b>'); }
      else if (it.condition && it.condition !== 'Serviceable') { banner(kind + '-banner', 'err', lbl + ' is <b>' + esc(it.condition) + '</b> — only Serviceable firearms can be issued'); }
      else { banner(kind + '-banner', 'ok', '<b>Available</b> — ' + lbl); }
      applyPurpose();
    }
  }

  var _typeInit = true;
  var _typeInit = true;
  function onType() {
    var r = isReturn();
    if (!_typeInit) {            // switching type: start the firearm part fresh
      ['pistol', 'rifle'].forEach(function (k) { setSel(k, ''); clearWeapon(k); banner(k + '-banner', null); });
    }
    _typeInit = false;
    if (!_typeInit) {            // switching type: start the firearm part fresh
      ['pistol', 'rifle'].forEach(function (k) { setSel(k, ''); clearWeapon(k); banner(k + '-banner', null); });
    }
    _typeInit = false;
    document.querySelectorAll('.withdraw-only').forEach(function (el) { el.style.display = r ? 'none' : ''; });
    if (!r) { $('#both-hint').style.display = 'none'; applyPurpose(); }
    else { $('#pistol-col').style.display = ''; $('#rifle-col').style.display = ''; }
    onPersonnel();
    ['pistol', 'rifle'].forEach(function (k) { if (byName(k).value) { onWeapon(k); } });
    document.body.classList.toggle('mode-return', r);
  }

  function defaultDeadline() {
    var el = byName('return_by'); if (!el || el.value) { return; }
    var h = (D.settings || {}).tr_default_return_hours || 24;
    var d = new Date(Date.now() + h * 3600e3); d.setSeconds(0, 0);
    var pad = function (n) { return String(n).padStart(2, '0'); };
    el.value = d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate()) + 'T' + pad(d.getHours()) + ':' + pad(d.getMinutes());
  }

  function init() {
    if (!byName('transaction_type')) { return; }
    searchable(byName('personnel'), 'Search personnel — name, rank, AFSN or ID…');
    searchable(byName('pistol'), 'Search pistol — model, serial or number…');
    searchable(byName('rifle'), 'Search rifle — model, serial or number…');
    byName('transaction_type').addEventListener('change', onType);
    byName('personnel').addEventListener('change', onPersonnel);
    byName('pistol').addEventListener('change', function () { onWeapon('pistol'); });
    byName('rifle').addEventListener('change', function () { onWeapon('rifle'); });
    byName('purpose').addEventListener('change', applyPurpose);
    byName('rifle_magazine').addEventListener('change', applyPurpose);
    fillPools('pistol'); fillPools('rifle');
    var keep = D.keep || {};
    Object.keys(keep).forEach(function (k) { var el = byName(k); if (el && el.type !== 'checkbox') { el.value = keep[k]; } });
    defaultDeadline();
    onType();
    byName('txn-form') ; document.getElementById('txn-form').addEventListener('submit', function (e) {
      var b = document.getElementById('submit-btn'); if (b) { b.disabled = true; b.textContent = 'Saving…'; }
    });
  }
  if (document.readyState === 'loading') { document.addEventListener('DOMContentLoaded', init); } else { init(); }

  /* ── list filter (Personnel / Inventory / Logs pages) ────────────────── */
  document.addEventListener('input', function (e) {
    if (!e.target.matches('[data-filter]')) { return; }
    var tbl = document.getElementById(e.target.dataset.filter);
    var w = e.target.value.toLowerCase().trim().split(/\s+/).filter(Boolean), n = 0, t = 0;
    Array.prototype.forEach.call(tbl.tBodies[0].rows, function (tr) {
      t++; var ok = w.every(function (x) { return tr.textContent.toLowerCase().indexOf(x) > -1; });
      tr.style.display = ok ? '' : 'none'; if (ok) { n++; }
    });
    var c = document.getElementById(e.target.dataset.filter + '-count'); if (c) { c.textContent = n + ' of ' + t; }
  });
}());
"""

CSS = """
:root{--bg:#0b1324;--side:#0f1b33;--card:#16233d;--border:#25385c;--text:#e6edf7;--muted:#8fa3bf;--blue:#2563eb;--amber:#f59e0b;--green:#22c55e;--red:#ef4444;--radius:.6rem}
*{box-sizing:border-box}body{margin:0;font-family:'Segoe UI',Arial,sans-serif;background:var(--bg);color:var(--text);font-size:14px}
a{color:inherit}
.layout{display:flex;min-height:100vh}
.side{width:230px;background:var(--side);border-right:1px solid var(--border);display:flex;flex-direction:column;position:sticky;top:0;height:100vh}
.brand{padding:1rem 1.1rem;border-bottom:1px solid var(--border)}.brand b{font-size:1.05rem;letter-spacing:.04em}
.brand small{display:block;color:var(--muted);font-size:.7rem;margin-top:2px}
.nav-h{font-size:.64rem;font-weight:700;color:var(--muted);letter-spacing:.12em;text-transform:uppercase;padding:.9rem 1.1rem .3rem}
.nav a{display:block;padding:.48rem 1.1rem .48rem 1.6rem;text-decoration:none;color:#c9d6ea;font-size:.88rem}
.nav a:hover{background:rgba(255,255,255,.04)}.nav a.on{background:rgba(245,158,11,.12);color:var(--amber);border-left:3px solid var(--amber);padding-left:calc(1.6rem - 3px)}
.side-foot{margin-top:auto;padding:.9rem 1.1rem;border-top:1px solid var(--border);font-size:.8rem}
.main{flex:1;min-width:0}
.topbar{display:flex;align-items:center;gap:1rem;padding:.8rem 1.4rem;border-bottom:1px solid var(--border);background:#0d1830;position:sticky;top:0;z-index:5}
.topbar h1{font-size:1.05rem;margin:0}.topbar .sub{color:var(--muted);font-size:.8rem}
.topbar .right{margin-left:auto;display:flex;gap:.6rem;align-items:center}
.pill{padding:.22rem .65rem;border-radius:999px;font-size:.74rem;font-weight:700}
.on-pill{background:#14532d;color:#86efac}.off-pill{background:#7f1d1d;color:#fecaca}
.content{padding:1.2rem 1.4rem;max-width:1200px}
.card{background:var(--card);border:1px solid var(--border);border-radius:var(--radius);padding:1rem 1.15rem;margin-bottom:1rem}
.card h3{margin:0 0 .7rem;font-size:.78rem;letter-spacing:.08em;text-transform:uppercase}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:1.1rem}.grid4{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:1rem}
@media(max-width:900px){.grid2{grid-template-columns:1fr}.side{display:none}}
label.f{display:block;font-size:.78rem;color:var(--muted);margin:.6rem 0 .25rem}
input,select,textarea{width:100%;background:#0b1528;color:var(--text);border:1px solid #33496e;border-radius:.4rem;padding:.5rem .65rem;font-size:.88rem;font-family:inherit}
input:focus,select:focus,textarea:focus{outline:none;border-color:#3b82f6}
input[type=checkbox]{width:auto;margin-right:.4rem;accent-color:var(--blue)}
.chk{display:flex;align-items:center;font-size:.85rem;margin:.35rem 0}
.btn{display:inline-block;background:var(--blue);color:#fff;border:0;border-radius:.4rem;padding:.55rem 1.1rem;font-weight:700;cursor:pointer;text-decoration:none;font-size:.86rem}
.btn.sec{background:#2a3b5c}.btn.amber{background:var(--amber);color:#111}.btn:disabled{opacity:.6}
.banner{margin-top:.45rem;padding:.5rem .7rem;border-radius:.4rem;font-size:.8rem;line-height:1.55}
.banner.ok{background:rgba(34,197,94,.1);border:1px solid rgba(34,197,94,.5);color:#bbf7d0}
.banner.warn{background:rgba(245,158,11,.1);border:1px solid rgba(245,158,11,.5);color:#fde68a}
.banner.err{background:rgba(239,68,68,.1);border:1px solid rgba(239,68,68,.55);color:#fecaca}
.banner.info{background:rgba(59,130,246,.1);border:1px solid rgba(59,130,246,.5);color:#bfdbfe}
.t-green{color:#4ade80}.t-red{color:#f87171}
.msg{padding:.65rem .85rem;border-radius:.45rem;margin-bottom:1rem;font-size:.86rem}
.msg.ok{background:#052e16;border:1px solid #15803d;color:#bbf7d0}.msg.err{background:#450a0a;border:1px solid #b91c1c;color:#fecaca}
.msg.warn{background:#422006;border:1px solid #b45309;color:#fde68a}
table.dt{width:100%;border-collapse:collapse;font-size:.82rem;font-variant-numeric:tabular-nums}
.dt th{text-align:left;font-size:.66rem;text-transform:uppercase;letter-spacing:.05em;color:var(--muted);padding:.45rem .55rem;border-bottom:1px solid var(--border)}
.dt td{padding:.45rem .55rem;border-bottom:1px solid rgba(255,255,255,.05);vertical-align:top}
.dt tbody tr:hover{background:rgba(255,255,255,.03)}
.badge{display:inline-block;padding:.12rem .5rem;border-radius:999px;font-size:.7rem;font-weight:700}
.b-avail{background:rgba(34,197,94,.15);color:#4ade80}.b-iss{background:rgba(249,115,22,.15);color:#fb923c}
.b-other{background:rgba(148,163,184,.15);color:#cbd5e1}.b-pend{background:rgba(245,158,11,.15);color:#fbbf24}
.b-acc{background:rgba(34,197,94,.15);color:#4ade80}.b-rej{background:rgba(239,68,68,.15);color:#f87171}
.stat{background:var(--card);border:1px solid var(--border);border-radius:var(--radius);padding:1rem 1.1rem;border-top:3px solid var(--blue)}
.stat .l{font-size:.72rem;font-weight:700;letter-spacing:.08em;text-transform:uppercase}.stat .v{font-size:2rem;font-weight:700;margin:.2rem 0}
.kv{display:flex;justify-content:space-between;font-size:.78rem;padding:1px 0}.kv b{font-variant-numeric:tabular-nums}
.muted{color:var(--muted);font-size:.78rem}code{background:#0b1528;padding:.15rem .4rem;border-radius:.3rem;font-size:.78rem;word-break:break-all}
.filter{display:flex;gap:.6rem;align-items:center;margin-bottom:.7rem}.filter input{max-width:360px}
.ss-wrap{position:relative}.ss-input{padding-right:2rem}
.ss-clear{position:absolute;right:.4rem;top:.4rem;background:none;border:0;color:var(--muted);font-size:1.1rem;cursor:pointer}
.ss-list{position:absolute;z-index:20;left:0;right:0;top:calc(100% + 2px);max-height:280px;overflow:auto;background:#13203a;border:1px solid #33496e;border-radius:.4rem;box-shadow:0 10px 28px rgba(0,0,0,.5);display:none}
.ss-list.open{display:block}.ss-opt{padding:.42rem .7rem;cursor:pointer;font-size:.84rem}.ss-opt.active,.ss-opt:hover{background:rgba(59,130,246,.2)}
.ss-opt mark{background:rgba(250,204,21,.35);color:inherit}.ss-count,.ss-empty{padding:.3rem .7rem;font-size:.7rem;color:var(--muted)}
hr.sep{border:0;border-top:1px solid var(--border);margin:.9rem 0}
"""


def esc(v):
    return html.escape('' if v is None else str(v))


def options(items, selected='', blank='— none —'):
    out = [f'<option value="">{blank}</option>'] if blank is not None else []
    for val, lbl in items:
        out.append(f'<option value="{esc(val)}"{" selected" if str(val) == str(selected) else ""}>{esc(lbl)}</option>')
    return ''.join(out)


def pending_count():
    with db() as con:
        return con.execute("SELECT COUNT(*) FROM outbox WHERE status='pending'").fetchone()[0]


NAV = [('MAIN', [('/', 'Dashboard')]),
       ('OPERATIONS', [('/transactions', 'Transaction Logs'), ('/new', 'New Transaction'), ('/queue', 'Sync Queue')]),
       ('RECORDS', [('/personnel', 'Personnel'), ('/inventory', 'Inventory')]),
       ('SYSTEM', [('/settings', 'Settings')])]


def page(title, body, active='', sub='', authed=True):
    if not authed:
        return (f'<!doctype html><html><head><meta charset="utf-8"><title>ARMGUARD Local</title><style>{CSS}</style>'
                f'</head><body>{body}</body></html>')
    nav = ''.join('<div class="nav-h">' + h + '</div><div class="nav">' + ''.join(
        f'<a href="{u}" class="{"on" if u == active else ""}">{esc(t)}</a>' for u, t in items) + '</div>'
        for h, items in NAV)
    n = pending_count()
    online = STATE['online']
    pill = (f'<span class="pill {"on-pill" if online else "off-pill"}">'
            f'{"Server online" if online else "Offline — saving locally"}</span>')
    quit_form = (f'<form method="post" action="/quit" style="margin:0" onsubmit="return confirm(\'Quit ARMGUARD Local? '
                 f'Unsynced transactions stay saved.\')"><input type="hidden" name="csrf" value="{CSRF}">'
                 f'<button class="btn sec" style="padding:.35rem .8rem">Quit app</button></form>')
    return (f'<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{esc(title)} — ARMGUARD Local</title><style>{CSS}</style></head><body><div class="layout">'
            f'<aside class="side"><div class="brand"><b>ARMGUARD</b><small>LOCAL APP · {esc(get_setting("last_operator") or "—")}</small></div>'
            f'{nav}<div class="side-foot">{pill}<div class="muted" style="margin-top:.4rem">{n} waiting to sync</div>'
            f'<div style="margin-top:.6rem"><a href="/logout" class="muted">Lock</a></div></div></aside>'
            f'<div class="main"><div class="topbar"><h1>{esc(title)}</h1><span class="sub">{esc(sub)}</span>'
            f'<div class="right">{"<a class=\'btn amber\' href=\'/new\'>+ New Transaction</a>" if active != "/new" else ""}{quit_form}</div></div>'
            f'<div class="content">{body}</div></div></div><script>{FORM_JS}</script></body></html>')


def _no_data():
    return ('<div class="msg warn">No data downloaded yet. Open <a href="/settings"><b>Settings</b></a>, '
            'connect to the server once, and personnel and inventory will be saved here for offline use.</div>')


def _badge(status):
    cls = {'Available': 'b-avail', 'Issued': 'b-iss', 'pending': 'b-pend', 'accepted': 'b-acc',
           'rejected': 'b-rej'}.get(status, 'b-other')
    return f'<span class="badge {cls}">{esc(status)}</span>'


def dashboard_page():
    data, updated, people, pistols, rifles = effective_state()
    if not data:
        return page('Dashboard', _no_data(), '/', 'Overview')
    pv, rv = list(pistols.values()), list(rifles.values())
    def cnt(lst, st):
        return sum(1 for x in lst if x.get('status') == st)
    act = sum(1 for p in people.values() if p.get('status') == 'Active')
    with db() as con:
        today = datetime.now().astimezone().date().isoformat()
        rows = con.execute('SELECT fields, created_at, status FROM outbox').fetchall()
    loc_today = [json.loads(r['fields']) for r in rows
                 if datetime.fromisoformat(r['created_at']).astimezone().date().isoformat() == today]
    srv = data.get('dashboard', {})
    w_today = srv.get('withdrawals_today', 0) + sum(1 for f in loc_today if f.get('transaction_type') == 'Withdrawal'
                                                    and True)
    def stat(title, val, color, rows_):
        return (f'<div class="stat" style="border-top-color:{color}"><div class="l">{title}</div><div class="v">{val}</div>'
                + ''.join(f'<div class="kv"><span style="color:{c}">{esc(k)}</span><b>{v}</b></div>' for k, v, c in rows_)
                + '</div>')
    issued_p, issued_r = cnt(pv, 'Issued'), cnt(rv, 'Issued')
    pend_local = sum(1 for r in rows if r['status'] == 'pending')
    body = ('<div class="grid4">'
            + stat('Personnel', act, '#3b82f6', [('Active', act, '#4ade80'),
                                                  ('Inactive', len(people) - act, '#8fa3bf')])
            + stat('Firearms', len(pv) + len(rv), '#6366f1',
                   [('Pistols available', cnt(pv, 'Available'), '#4ade80'), ('Rifles available', cnt(rv, 'Available'), '#4ade80'),
                    ('Other (maint./turn-in)', len(pv) + len(rv) - cnt(pv, 'Available') - cnt(rv, 'Available') - issued_p - issued_r, '#8fa3bf')])
            + stat('Issued Firearms', issued_p + issued_r, '#f97316', [('Pistol', issued_p, '#a855f7'), ('Rifle', issued_r, '#eab308')])
            + stat('Waiting to sync', pend_local, '#f59e0b',
                   [('Server', 'online' if STATE['online'] else 'offline', '#4ade80' if STATE['online'] else '#f87171'),
                    ('Last sync', esc((STATE['last_sync'] or 'never')[:19].replace('T', ' ')), '#8fa3bf')])
            + '</div>')
    issued_rows = ''
    for p in sorted(people.values(), key=lambda x: x.get('label', '')):
        if p.get('pistol_issued') or p.get('rifle_issued'):
            items = ' + '.join(esc((pistols.get(p['pistol_issued']) or {}).get('label', p['pistol_issued'])) for _ in [0] if p.get('pistol_issued'))
            if p.get('rifle_issued'):
                items = (items + ' + ' if items else '') + esc((rifles.get(p['rifle_issued']) or {}).get('label', p['rifle_issued']))
            issued_rows += (f'<tr><td>{esc(p["label"])}</td><td>{items}</td>'
                            f'<td>{esc((p.get("open") or {}).get("issuance_type", ""))}</td>'
                            f'<td><a class="btn sec" style="padding:.25rem .6rem" href="/new?type=Return&personnel={urllib.parse.quote(p["id"])}">Return</a></td></tr>')
    body += ('<div class="card"><h3>Currently issued</h3>'
             + (f'<table class="dt"><thead><tr><th>Personnel</th><th>Firearms</th><th>Issuance</th><th></th></tr></thead>'
                f'<tbody>{issued_rows}</tbody></table>' if issued_rows else '<div class="muted">Nothing is issued.</div>')
             + f'<p class="muted">Includes transactions saved on this PC that haven\'t synced yet. Server data as of {esc((updated or "")[:19].replace("T", " "))} UTC.</p></div>')
    return page('Dashboard', body, '/', 'Overview & real-time status')


def form_page(msg='', err='', f=None):
    f = f or {}
    data, updated, people, pistols, rifles = effective_state()
    if not data:
        return page('New Transaction', _no_data(), '/new')
    ttype = f.get('transaction_type', 'Withdrawal')
    pp = [(p['id'], p['label'] + ('' if p.get('status') == 'Active' else ' (Inactive)') + f"  ·  ID {p['id']}")
          for p in sorted(people.values(), key=lambda x: x.get('label', ''))]
    pi = [(i, f"{x['label']} — {x['status']}") for i, x in pistols.items()]
    ri = [(i, f"{x['label']} — {x['status']}") for i, x in rifles.items()]
    pu = [(p['name'], p['name']) for p in data.get('purposes', [])]
    js_data = {k: data.get(k) for k in ('magazines', 'ammunition', 'purpose_config', 'mag_compat', 'ammo_compat', 'settings')}
    js_data.update(personnel=list(people.values()), pistols=list(pistols.values()), rifles=list(rifles.values()),
                   keep={k: v for k, v in f.items() if not isinstance(v, bool)})
    def v(k):
        return esc(f.get(k, ''))
    def chk(k):
        return ' checked' if f.get(k) else ''
    def col(kind, title):
        acc = ([('include_pistol_holster', 'Pistol holster'), ('include_magazine_pouch', 'Magazine pouch')] if kind == 'pistol'
               else [('include_rifle_sling', 'Rifle sling'), ('include_bandoleer', 'Bandoleer')])
        return (f'<div id="{kind}-col"><label class="f">{title}</label>'
                f'<select name="{kind}">{options(pi if kind == "pistol" else ri, f.get(kind))}</select>'
                f'<div id="{kind}-banner" class="banner" style="display:none"></div>'
                f'<label class="f">{title} magazine</label><select name="{kind}_magazine"></select>'
                f'<label class="f">{title} magazine qty</label><input type="number" min="0" name="{kind}_magazine_quantity" value="{v(kind + "_magazine_quantity")}">'
                f'<label class="f">{title} ammunition</label><select name="{kind}_ammunition"></select>'
                f'<label class="f">{title} rounds</label><input type="number" min="0" name="{kind}_ammunition_quantity" value="{v(kind + "_ammunition_quantity")}">'
                + ''.join(f'<label class="chk"><input type="checkbox" name="{n}"{chk(n)}>{t}</label>' for n, t in acc)
                + '</div>')
    body = (f'{"<div class=\'msg ok\'>" + esc(msg) + "</div>" if msg else ""}{"<div class=\'msg err\'>" + err + "</div>" if err else ""}'
            f'<form method="post" action="/submit" id="txn-form" class="card" autocomplete="off">'
            f'<input type="hidden" name="csrf" value="{CSRF}">'
            f'<div class="grid2"><div><label class="f">Type *</label><select name="transaction_type">'
            f'{options([("Withdrawal", "Withdrawal"), ("Return", "Return")], ttype, None)}</select></div>'
            f'<div><label class="f">Operator (your name) *</label><input name="operator" required value="{esc(f.get("operator") or get_setting("last_operator"))}"></div></div>'
            f'<div class="grid2 withdraw-only"><div><label class="f">Issuance *</label><select name="issuance_type">'
            f'{options([("TR (Temporary Receipt)", "TR (Temporary Receipt)")], "TR (Temporary Receipt)", None)}</select>'
            f'<div class="muted" style="margin-top:.3rem">PAR needs the signed PDF upload — record PAR withdrawals on the web app.</div></div>'
            f'<div><label class="f">Purpose *</label><select name="purpose">{options(pu, f.get("purpose"), "— select —")}</select>'
            f'<div id="other-wrap" style="display:none"><label class="f">Specify purpose *</label><input name="purpose_other" value="{v("purpose_other")}"></div></div></div>'
            f'<hr class="sep"><label class="f">Personnel *</label><select name="personnel" required>{options(pp, f.get("personnel"), "— select —")}</select>'
            f'<div id="personnel-banner" class="banner" style="display:none"></div>'
            f'<div id="both-hint" class="banner info" style="display:none"><b>This personnel has both a pistol and a rifle issued.</b> '
            f'Return both now, or clear one firearm to return only the other — its magazines, ammunition and accessories stay issued with it.</div>'
            f'<hr class="sep"><div class="grid2">{col("pistol", "Pistol")}{col("rifle", "Rifle")}</div>'
            f'<hr class="sep"><div class="grid2"><div class="withdraw-only"><label class="f">Return deadline (TR) *</label>'
            f'<input type="datetime-local" name="return_by" value="{v("return_by")}"></div>'
            f'<div><label class="f">Remarks</label><input name="notes" value="{v("notes")}"></div></div>'
            f'<button type="submit" class="btn" id="submit-btn" style="margin-top:1rem">Submit</button>'
            f'<p class="muted">Sent to the server immediately when online, otherwise as soon as it\'s back. The server re-checks every rule. '
            f'Data as of {esc((updated or "never")[:19].replace("T", " "))} UTC.</p></form>'
            f'<script>window.AGL={json.dumps(js_data).replace("</", "<\\/")};</script>')
    return page('New Transaction', body, '/new', 'Withdrawal / Return')


def personnel_page():
    data, updated, people, pistols, rifles = effective_state()
    if not data:
        return page('Personnel', _no_data(), '/personnel')
    rows = ''.join(
        f'<tr><td>{esc(p["id"])}</td><td>{esc(p.get("rank"))}</td><td>{esc(p.get("name"))}</td><td>{esc(p.get("afsn"))}</td>'
        f'<td>{_badge(p.get("status"))}</td>'
        f'<td>{esc((pistols.get(p.get("pistol_issued")) or {}).get("label", p.get("pistol_issued")) or "—")}</td>'
        f'<td>{esc((rifles.get(p.get("rifle_issued")) or {}).get("label", p.get("rifle_issued")) or "—")}</td></tr>'
        for p in sorted(people.values(), key=lambda x: x.get('label', '')))
    body = (f'<div class="card"><div class="filter"><input data-filter="tbl-pers" placeholder="Search name, rank, AFSN, ID or firearm…">'
            f'<span class="muted" id="tbl-pers-count">{len(people)} of {len(people)}</span></div>'
            f'<table class="dt" id="tbl-pers"><thead><tr><th>ID</th><th>Rank</th><th>Name</th><th>AFSN</th><th>Status</th>'
            f'<th>Pistol issued</th><th>Rifle issued</th></tr></thead><tbody>{rows}</tbody></table></div>')
    return page('Personnel', body, '/personnel', f'{len(people)} records')


def inventory_page():
    data, updated, people, pistols, rifles = effective_state()
    if not data:
        return page('Inventory', _no_data(), '/inventory')
    arms = [('Pistol', x) for x in pistols.values()] + [('Rifle', x) for x in rifles.values()]
    holder = {p['id']: p['label'] for p in people.values()}
    rows = ''.join(
        f'<tr><td>{k}</td><td>{esc(x.get("model"))}</td><td>{esc(x.get("serial"))}</td><td>{esc(x.get("item_number"))}</td>'
        f'<td>{_badge(x.get("status"))}</td><td>{esc(x.get("condition"))}</td><td>{esc(holder.get(x.get("issued_to"), ""))}</td></tr>'
        for k, x in arms)
    pool = lambda lst, fmt: ''.join(f'<tr><td>{esc(fmt(m))}</td><td style="text-align:right">{m.get("quantity", 0):,}</td></tr>' for m in lst)
    body = (f'<div class="card"><h3>Firearms</h3><div class="filter"><input data-filter="tbl-arms" placeholder="Search model, serial, number or holder…">'
            f'<span class="muted" id="tbl-arms-count">{len(arms)} of {len(arms)}</span></div>'
            f'<table class="dt" id="tbl-arms"><thead><tr><th>Type</th><th>Model</th><th>Serial</th><th>No.</th><th>Status</th>'
            f'<th>Condition</th><th>Issued to</th></tr></thead><tbody>{rows}</tbody></table></div>'
            f'<div class="grid2"><div class="card"><h3>Magazines (on stock)</h3><table class="dt"><tbody>'
            f'{pool(data.get("magazines", []), lambda m: m["label"])}</tbody></table></div>'
            f'<div class="card"><h3>Ammunition (rounds on stock)</h3><table class="dt"><tbody>'
            f'{pool(data.get("ammunition", []), lambda a: a["label"])}</tbody></table>'
            f'<h3 style="margin-top:1rem">Accessories (on stock)</h3><table class="dt"><tbody>'
            f'{pool(data.get("accessories", []), lambda a: a["type"])}</tbody></table></div></div>'
            f'<p class="muted">Stock figures are from the server as of {esc((updated or "")[:19].replace("T", " "))} UTC.</p>')
    return page('Inventory', body, '/inventory', 'Firearms & consumables')


def transactions_page():
    data, updated = get_lookups()
    with db() as con:
        loc = con.execute('SELECT * FROM outbox ORDER BY created_at DESC LIMIT 200').fetchall()
    rows = ''
    for r in loc:
        if r['status'] == 'accepted':
            continue  # shown in the server list once synced
        rows += (f'<tr><td>{_badge(r["status"])}</td><td>{esc(r["created_at"][:19].replace("T", " "))}</td>'
                 f'<td>{esc(r["summary"])}</td><td>{esc(r["operator"])}</td><td>{esc(r["error"])}</td></tr>')
    srows = ''.join(
        f'<tr><td>#{t["id"]}</td><td>{esc(t["timestamp"][:16].replace("T", " "))}</td><td>{esc(t["type"])}</td>'
        f'<td>{esc(t["personnel"])}</td><td>{esc(" + ".join(x for x in (t.get("pistol"), t.get("rifle")) if x))}</td>'
        f'<td>{esc(t["issuance_type"][:3])}</td><td>{esc(t["purpose"])}</td><td>{esc(t["by"])}</td></tr>'
        for t in data.get('recent_transactions', []))
    body = ((f'<div class="card"><h3>On this PC — not yet on the server</h3><table class="dt"><thead><tr><th>Status</th><th>Recorded</th>'
             f'<th>Transaction</th><th>Operator</th><th>Server message</th></tr></thead><tbody>{rows}</tbody></table></div>' if rows else '')
            + f'<div class="card"><h3>Latest on the server</h3><div class="filter"><input data-filter="tbl-txn" placeholder="Search…">'
            f'<span class="muted" id="tbl-txn-count"></span></div><table class="dt" id="tbl-txn"><thead><tr><th>#</th><th>Date</th><th>Type</th>'
            f'<th>Personnel</th><th>Firearms</th><th>Iss.</th><th>Purpose</th><th>By</th></tr></thead><tbody>'
            f'{srows or "<tr><td colspan=8 class=muted>No data yet.</td></tr>"}</tbody></table>'
            f'<p class="muted">The last 50 server transactions, as of {esc((updated or "")[:19].replace("T", " "))} UTC.</p></div>')
    return page('Transaction Logs', body, '/transactions', 'Server + this PC')


def queue_page():
    with db() as con:
        rows = con.execute('SELECT * FROM outbox ORDER BY created_at DESC LIMIT 300').fetchall()
    trs = ''.join(
        f'<tr><td>{esc(r["created_at"][:19].replace("T", " "))}</td><td>{esc(r["summary"])}</td><td>{esc(r["operator"])}</td>'
        f'<td>{_badge(r["status"])}{" #" + esc(r["server_txn"]) if r["server_txn"] else ""}</td><td>{esc(r["error"])}</td></tr>'
        for r in rows) or '<tr><td colspan="5" class="muted">Nothing recorded yet.</td></tr>'
    err = f'<div class="msg err">{esc(STATE["last_error"])}</div>' if STATE['last_error'] else ''
    body = (f'{err}<div class="card"><form method="post" action="/sync" style="display:flex;gap:1rem;align-items:center;margin-bottom:.6rem">'
            f'<input type="hidden" name="csrf" value="{CSRF}"><span class="muted">Last sync: {esc((STATE["last_sync"] or "never")[:19].replace("T", " "))}</span>'
            f'<button type="submit" class="btn sec">Sync now</button></form>'
            f'<table class="dt"><thead><tr><th>Recorded (UTC)</th><th>Transaction</th><th>Operator</th><th>Status</th><th>Server message</th></tr></thead>'
            f'<tbody>{trs}</tbody></table>'
            f'<p class="muted"><b>pending</b> = waiting for the server · <b>accepted</b> = saved on the server · '
            f'<b>rejected</b> = refused by the server (see message) — record it again correctly if needed.</p></div>')
    return page('Sync Queue', body, '/queue', 'Transactions recorded on this PC')


def settings_page(msg='', err=''):
    has_key = bool(get_setting('api_key_enc'))
    body = (f'{"<div class=\'msg ok\'>" + esc(msg) + "</div>" if msg else ""}{"<div class=\'msg err\'>" + esc(err) + "</div>" if err else ""}'
            f'<div class="card"><h3>Register this PC in Django Admin → Local App clients</h3>'
            f'<label class="f">This PC\'s MAC address (add to the client\'s allowed MAC list)</label><code>{MAC}</code>'
            f'<label class="f">App hash (add to the client\'s approved app hashes)</label><code>{APP_HASH}</code>'
            f'<label class="f">App version</label><code>{APP_VERSION}{" (installed)" if FROZEN else " (script)"}</code>'
            f'<label class="f">Local data folder</label><code>{esc(DATA_DIR)}</code></div>'
            f'<form method="post" action="/settings" class="card"><h3>Connection</h3><input type="hidden" name="csrf" value="{CSRF}">'
            f'<label class="f">Server URL (e.g. https://192.168.1.100)</label><input name="server_url" value="{esc(get_setting("server_url"))}">'
            f'<label class="f">API key {"(saved — leave blank to keep)" if has_key else ""}</label>'
            f'<input name="api_key" type="password" autocomplete="off" placeholder="agl_…">'
            f'<label class="f">Server certificate file (.crt) for a self-signed HTTPS server — optional</label>'
            f'<input name="ca_file" value="{esc(get_setting("ca_file"))}">'
            f'<label class="f">Change local PIN (optional)</label><input name="new_pin" type="password" autocomplete="off">'
            f'<button type="submit" class="btn" style="margin-top:.9rem">Save settings</button></form>'
            f'<form method="post" action="/test" class="card"><h3>Connection test</h3><input type="hidden" name="csrf" value="{CSRF}">'
            f'<p class="muted">Checks the API key, app hash, MAC address and signature with the server, then downloads fresh data.</p>'
            f'<button type="submit" class="btn sec">Test connection</button></form>')
    return page('Settings', body, '/settings', 'Connection & security')


def login_page(err=''):
    first = not pin_is_set()
    body = (f'<form method="post" action="/login" class="card" style="max-width:380px;margin:12vh auto">'
            f'<input type="hidden" name="csrf" value="{CSRF}"><h3 style="font-size:1rem">ARMGUARD Local</h3>'
            f'<div class="muted">{"Create a local PIN to protect this app." if first else "Enter your PIN to unlock."}</div>'
            f'{"<div class=\'msg err\' style=\'margin-top:.7rem\'>" + esc(err) + "</div>" if err else ""}'
            f'<label class="f">PIN (at least 6 characters)</label><input name="pin" type="password" autofocus required>'
            f'{"<label class=f>Repeat PIN</label><input name=pin2 type=password required>" if first else ""}'
            f'<button type="submit" class="btn" style="margin-top:.9rem;width:100%">{"Set PIN" if first else "Unlock"}</button></form>')
    return page('Login', body, authed=False)


TXN_FIELDS = ['transaction_type', 'personnel', 'pistol', 'rifle', 'pistol_magazine', 'pistol_magazine_quantity',
              'rifle_magazine', 'rifle_magazine_quantity', 'pistol_ammunition', 'pistol_ammunition_quantity',
              'rifle_ammunition', 'rifle_ammunition_quantity', 'issuance_type', 'purpose', 'purpose_other',
              'return_by', 'notes', 'include_pistol_holster', 'include_magazine_pouch',
              'include_rifle_sling', 'include_bandoleer']


class Handler(BaseHTTPRequestHandler):
    server_version = 'ArmGuardLocal'

    def log_message(self, *a):
        pass

    # helpers
    def _authed(self):
        c = self.headers.get('Cookie', '')
        return f'agl_session={SESSION_TOKEN}' in c.replace(' ', '').split(';')

    def _send(self, html_text, status=200, cookie=None):
        b = html_text.encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(b)))
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Content-Security-Policy', "default-src 'self'; style-src 'unsafe-inline'")
        self.send_header('Cache-Control', 'no-store')
        if cookie:
            self.send_header('Set-Cookie', cookie)
        self.end_headers()
        self.wfile.write(b)

    def _redirect(self, to, cookie=None):
        self.send_response(303)
        self.send_header('Location', to)
        if cookie:
            self.send_header('Set-Cookie', cookie)
        self.end_headers()

    def _form(self):
        n = int(self.headers.get('Content-Length') or 0)
        if n > 100_000:
            return {}
        q = urllib.parse.parse_qs(self.rfile.read(n).decode('utf-8'), keep_blank_values=True)
        return {k: v[0] for k, v in q.items()}

    def _host_ok(self):
        return self.headers.get('Host', '').split(':')[0] in ('127.0.0.1', 'localhost')

    # routes
    def do_GET(self):
        if not self._host_ok():
            return self._send('Forbidden', 403)
        path = urllib.parse.urlparse(self.path).path
        if path == '/__alive':
            b = b'armguard-local'
            self.send_response(200); self.send_header('Content-Length', str(len(b))); self.end_headers()
            return self.wfile.write(b)
        if path == '/logout':
            return self._redirect('/login', 'agl_session=; Path=/; Max-Age=0; HttpOnly; SameSite=Strict')
        if not self._authed():
            return self._send(login_page())
        q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).items()}
        routes = {'/queue': queue_page, '/settings': settings_page, '/personnel': personnel_page,
                  '/inventory': inventory_page, '/transactions': transactions_page, '/': dashboard_page}
        if path == '/new':
            pre = {}
            if q.get('type') in ('Withdrawal', 'Return'):
                pre['transaction_type'] = q['type']
            if q.get('personnel'):
                pre['personnel'] = q['personnel']
            return self._send(form_page(f=pre))
        return self._send(routes.get(path, dashboard_page)())

    def do_POST(self):
        if not self._host_ok():
            return self._send('Forbidden', 403)
        path = urllib.parse.urlparse(self.path).path
        f = self._form()
        if not hmac.compare_digest(f.get('csrf', ''), CSRF):
            return self._send('Invalid form token — reload the page.', 400)
        if path == '/login':
            pin = f.get('pin', '')
            if not pin_is_set():
                if len(pin) < 6 or pin != f.get('pin2'):
                    return self._send(login_page('PIN must be at least 6 characters and both entries must match.'))
                set_pin(pin)
            elif not check_pin(pin):
                time.sleep(1.5)
                return self._send(login_page('Wrong PIN.'))
            return self._redirect('/', f'agl_session={SESSION_TOKEN}; Path=/; HttpOnly; SameSite=Strict')
        if not self._authed():
            return self._redirect('/login')

        if path == '/submit':
            fields = {k: f.get(k, '').strip() for k in TXN_FIELDS if f.get(k, '').strip()}
            for k in ('include_pistol_holster', 'include_magazine_pouch', 'include_rifle_sling', 'include_bandoleer'):
                fields[k] = bool(f.get(k))
            if fields.get('transaction_type') == 'Return':
                for k in ('issuance_type', 'purpose', 'purpose_other', 'return_by'):
                    fields.pop(k, None)
            operator = f.get('operator', '').strip()
            _, _, people, pistols, rifles = effective_state()
            errs = local_validate(fields, people, pistols, rifles)
            if not operator:
                errs.append('Enter the operator name.')
            p = people.get(fields.get('personnel'), {})
            if fields.get('transaction_type') == 'Withdrawal' and fields.get('purpose'):
                cfg = (get_lookups()[0].get('purpose_config') or {}).get(fields['purpose'], {})
                if cfg.get('is_others_type') and not fields.get('purpose_other'):
                    errs.append('Specify the purpose when "Others" is selected.')
                if not fields.get('pistol'):
                    for k in ('pistol_magazine', 'pistol_magazine_quantity', 'pistol_ammunition', 'pistol_ammunition_quantity'):
                        fields.pop(k, None)
                    fields['include_pistol_holster'] = fields['include_magazine_pouch'] = False
                if not fields.get('rifle'):
                    for k in ('rifle_magazine', 'rifle_magazine_quantity', 'rifle_ammunition', 'rifle_ammunition_quantity'):
                        fields.pop(k, None)
                    fields['include_rifle_sling'] = fields['include_bandoleer'] = False
            if errs:
                return self._send(form_page(err='<br>'.join(esc(e) for e in errs), f={**fields, 'operator': operator}))
            person = people.get(fields['personnel'], {}).get('label', fields['personnel'])
            arms = ' + '.join(x for x in (fields.get('pistol'), fields.get('rifle')) if x)
            summary = f"{fields['transaction_type']}: {arms} — {person}"
            with _db_lock, db() as con:
                con.execute('INSERT INTO outbox(client_uuid, created_at, operator, fields, summary) VALUES (?,?,?,?,?)',
                            (str(uuid.uuid4()), now_iso(), operator, json.dumps(fields), summary))
            set_setting('last_operator', operator)
            _sync_now.set()
            note = 'sending to the server now.' if STATE['online'] else 'saved on this PC — it will be sent when the server is back.'
            return self._send(form_page(msg=f'Saved: {summary} — {note}', f={'transaction_type': fields['transaction_type']}))

        if path == '/quit':
            self._send(page('Stopped', '<div class="card">ARMGUARD Local has stopped. Unsynced transactions '
                            'are kept and will be sent the next time you open the app. You can close this tab.</div>',
                            authed=False))
            threading.Thread(target=SERVER.shutdown, daemon=True).start()
            return
        if path == '/sync':
            _sync_now.set()
            time.sleep(1.5)
            return self._redirect('/queue')

        if path == '/settings':
            url = f.get('server_url', '').strip().rstrip('/')
            if url and not url.startswith(('https://', 'http://')):
                return self._send(settings_page(err='Server URL must start with https:// (or http:// for testing).'))
            set_setting('server_url', url)
            set_setting('ca_file', f.get('ca_file', '').strip())
            if f.get('api_key', '').strip():
                set_setting('api_key_enc', protect(f['api_key'].strip()))
            if f.get('new_pin'):
                if len(f['new_pin']) < 6:
                    return self._send(settings_page(err='PIN must be at least 6 characters.'))
                set_pin(f['new_pin'])
            STATE['last_lookup'] = 0
            _sync_now.set()
            note = ' Warning: http:// is not encrypted — use https:// in production.' if url.startswith('http://') else ''
            return self._send(settings_page(msg='Settings saved.' + note))

        if path == '/test':
            try:
                r = server_request('GET', 'ping/')
                STATE['last_lookup'] = 0
                _sync_now.set()
                return self._send(settings_page(msg=f"Connected as '{r.get('client')}'. Server time {r.get('server_time')}."))
            except (ServerError, ConnectionError) as e:
                return self._send(settings_page(err=str(e)))
        return self._send('Not found', 404)


SERVER = None


class _Server(ThreadingHTTPServer):
    allow_reuse_address = False   # so a second copy can't bind the same port on Windows
    daemon_threads = True


def _already_running():
    try:
        with urllib.request.urlopen(f'http://127.0.0.1:{PORT}/__alive', timeout=2) as r:
            return r.read() == b'armguard-local'
    except Exception:
        return False


def main():
    global SERVER
    url = f'http://127.0.0.1:{PORT}/'
    if _already_running():                 # opened again from the shortcut
        webbrowser.open(url)
        return
    init_db()
    try:
        srv = _Server(('127.0.0.1', PORT), Handler)
    except OSError:
        webbrowser.open(url)
        return
    SERVER = srv
    threading.Thread(target=sync_loop, daemon=True).start()
    if sys.stdout:   # no console when installed as a windowed .exe
        print(f'ARMGUARD Local {APP_VERSION} running at {url}')
        print(f'  MAC address : {MAC}')
        print(f'  App hash    : {APP_HASH}')
        print('Keep this window open. Press Ctrl+C to stop.')
    if '--no-browser' not in sys.argv:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    main()
