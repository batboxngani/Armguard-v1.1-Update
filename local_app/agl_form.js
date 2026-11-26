/* ARMGUARD Local — form behaviour (mirrors the server's transaction_form.js).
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
