"""Background sync between this PC (offline node) and the ARMGUARD server.

Every SYNC_INTERVAL seconds:
  1. PUSH  — send transactions saved on this PC (oldest first) to /api/local/v1/sync/.
             The server applies each with the normal web-form rules.
  2. PULL  — if the server's data changed (or anything was pushed), download the full
             mirror from /api/local/v1/snapshot/ and replace the local working copy,
             so this PC shows exactly what the server has.
While the server is unreachable nothing is lost: transactions stay in the queue and the
local copy keeps working (stock, issued status and logs update locally as usual).
"""
import hashlib
import hmac
import json
import logging
import os
import ssl
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid

from django.conf import settings
from django.utils import timezone

logger = logging.getLogger('armguard.offline')

SYNC_INTERVAL = 15
_wake = threading.Event()
_started = {'on': False}
_lock = threading.Lock()


class ServerError(Exception):
    pass


def wake():
    _wake.set()


def app_hash():
    path = sys.executable if getattr(sys, 'frozen', False) else getattr(settings, 'ARMGUARD_LOCAL_HASH_FILE', '')
    if not path or not os.path.exists(path):
        return 'dev-' + ('0' * 60)
    with open(path, 'rb') as f:
        return hashlib.sha256(f.read()).hexdigest()


def mac_address():
    n = uuid.getnode()
    return ':'.join(f'{(n >> s) & 0xff:02X}' for s in range(40, -1, -8))


APP_HASH = None
MAC = mac_address()


def _hash():
    global APP_HASH
    if APP_HASH is None:
        APP_HASH = app_hash()
    return APP_HASH


def request(method, path, payload=None, timeout=15, raw=False):
    from .models import SyncConfig
    from .crypto import unprotect
    cfg = SyncConfig.get()
    base = (cfg.server_url or '').rstrip('/')
    key = unprotect(cfg.api_key_enc)
    if not base or not key:
        raise ServerError('Server URL or API key not set (Local App settings).')
    full = '/api/local/v1/' + path.lstrip('/')
    query = ''
    if '?' in full:
        full, query = full.split('?', 1)
        query = '?' + query
    body = json.dumps(payload).encode() if payload is not None else b''
    ts, nonce, ah = str(int(time.time())), str(uuid.uuid4()), _hash()
    msg = '\n'.join([method, full, ts, nonce, hashlib.sha256(body).hexdigest(), ah, MAC])
    sig = hmac.new(key.encode(), msg.encode(), hashlib.sha256).hexdigest()
    req = urllib.request.Request(base + full + query, data=body if method == 'POST' else None, method=method)
    for h, v in {'X-ArmGuard-Key': key, 'X-ArmGuard-App-Hash': ah, 'X-ArmGuard-MAC': MAC,
                 'X-ArmGuard-Timestamp': ts, 'X-ArmGuard-Nonce': nonce, 'X-ArmGuard-Signature': sig,
                 'Content-Type': 'application/json', 'User-Agent': 'ArmGuardLocal/2'}.items():
        req.add_header(h, v)
    ctx = ssl.create_default_context(cafile=cfg.ca_file or None) if base.startswith('https://') else None
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
            data = r.read()
            return data if raw else json.loads(data or b'{}')
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read()).get('error', '')
        except Exception:
            detail = ''
        raise ServerError(f'Server refused the request ({e.code}): {detail or e.reason}')
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise ConnectionError(str(getattr(e, 'reason', e)))


def push():
    from .models import PendingTransaction
    from datetime import timedelta
    # wait a few seconds so discrepancy reports filed with a Return are attached first
    rows = list(PendingTransaction.objects.filter(status='pending', created_at__lte=timezone.now() - timedelta(seconds=5))
                .order_by('created_at')[:50])
    if not rows:
        return 0
    batch = [dict(r.payload, client_uuid=str(r.client_uuid), created_at=r.created_at.isoformat(),
                  notes_suffix=f'[Recorded on ARMGUARD Local ({MAC}) at '
                               f'{timezone.localtime(r.created_at):%Y-%m-%d %H:%M} — local #{r.local_transaction_id}]')
             for r in rows]
    res = request('POST', 'sync/', {'transactions': batch}, timeout=120)
    by_id = {str(r.client_uuid): r for r in rows}
    for x in res.get('results', []):
        r = by_id.get(str(x.get('client_uuid')))
        if r:
            r.status = x.get('status') or 'rejected'
            r.server_transaction_id = x.get('transaction_id')
            r.error = x.get('error') or ''
            r.synced_at = timezone.now()
            r.save()
    return len(rows)


def pull(force=False):
    from .models import SyncConfig, PendingTransaction
    cfg = SyncConfig.get()
    ver = request('GET', 'version/').get('version', '')
    if not force and ver and ver == cfg.mirror_version:
        return False
    if PendingTransaction.objects.filter(status='pending').exists():
        return False            # never overwrite local work that hasn't reached the server
    snap = request('GET', 'snapshot/', timeout=180)
    from .mirror import apply_snapshot
    apply_snapshot(snap)
    cfg = SyncConfig.get()
    cfg.mirror_version = snap.get('version', '')
    cfg.mirrored_at = timezone.now()
    cfg.save(update_fields=['mirror_version', 'mirrored_at'])
    from .mirror import prefetch_media
    threading.Thread(target=prefetch_media, daemon=True).start()
    return True


def sync_once(force_pull=False):
    from .models import SyncConfig
    with _lock:
        cfg = SyncConfig.get()
        try:
            request('GET', 'ping/')
            pushed = push()
            pull(force=force_pull or bool(pushed))
            SyncConfig.objects.filter(pk=cfg.pk).update(online=True, last_ok_at=timezone.now(), last_error='')
        except ConnectionError as e:
            SyncConfig.objects.filter(pk=cfg.pk).update(online=False, last_error=f'Server offline: {e}')
        except ServerError as e:
            SyncConfig.objects.filter(pk=cfg.pk).update(online=False, last_error=str(e))
        except Exception as e:
            logger.exception('Sync failed')
            SyncConfig.objects.filter(pk=cfg.pk).update(last_error=f'Sync error: {e}')


def _loop():
    time.sleep(3)
    while True:
        try:
            from django.db import close_old_connections
            close_old_connections()
            sync_once()
        except Exception:
            logger.exception('sync loop')
        _wake.wait(SYNC_INTERVAL)
        _wake.clear()


def start_background_sync():
    if _started['on'] or not getattr(settings, 'ARMGUARD_OFFLINE_NODE', False):
        return
    _started['on'] = True
    threading.Thread(target=_loop, name='armguard-sync', daemon=True).start()
