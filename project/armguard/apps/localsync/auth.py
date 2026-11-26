"""
Request authentication for the Local App API.

Required headers on every request:
    X-ArmGuard-Key        full API key
    X-ArmGuard-App-Hash   SHA-256 of the Local App program file
    X-ArmGuard-MAC        MAC address of the PC
    X-ArmGuard-Timestamp  Unix time (seconds) — must be within ±5 minutes
    X-ArmGuard-Nonce      random UUID — each value accepted only once
    X-ArmGuard-Signature  hex HMAC-SHA256(key=API key, msg=signing_string)

signing_string = "\n".join([METHOD, PATH, TIMESTAMP, NONCE, sha256(body), APP_HASH, MAC])
"""
import functools
import hashlib
import hmac
import logging
import time

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from .models import LocalAccessLog, LocalClient, normalize_mac

logger = logging.getLogger('armguard.localsync')

MAX_CLOCK_SKEW = 300          # seconds
NONCE_TTL = 2 * MAX_CLOCK_SKEW + 60


class LocalAuthError(Exception):
    def __init__(self, status, reason, client=None):
        super().__init__(reason)
        self.status, self.reason, self.client = status, reason, client


def signing_string(method, path, timestamp, nonce, body, app_hash, mac):
    return '\n'.join([method.upper(), path, str(timestamp), nonce,
                      hashlib.sha256(body or b'').hexdigest(), app_hash, mac])


def sign(api_key, method, path, timestamp, nonce, body, app_hash, mac):
    msg = signing_string(method, path, timestamp, nonce, body, app_hash, mac)
    return hmac.new(api_key.encode('utf-8'), msg.encode('utf-8'), hashlib.sha256).hexdigest()


def _client_ip(request):
    return (request.META.get('HTTP_X_REAL_IP')
            or request.META.get('REMOTE_ADDR') or None)


def _allow_http():
    v = getattr(settings, 'ARMGUARD_LOCAL_ALLOW_HTTP', None)
    return settings.DEBUG if v is None else bool(v)


MAX_BODY = 60 * 1024 * 1024   # PAR PDFs / discrepancy photos travel base64-encoded


def raw_body(request):
    """Read the request body once without Django's 2.5 MB DATA_UPLOAD_MAX_MEMORY_SIZE cap."""
    if hasattr(request, '_agl_body'):
        return request._agl_body
    try:
        n = int(request.META.get('CONTENT_LENGTH') or 0)
    except ValueError:
        n = 0
    if n > MAX_BODY:
        raise LocalAuthError(413, 'Request too large.')
    request._agl_body = request.read(n) if n else b''
    return request._agl_body


def authenticate(request):
    h = request.headers
    key = h.get('X-ArmGuard-Key', '')
    app_hash = (h.get('X-ArmGuard-App-Hash', '') or '').strip().lower()
    mac_raw = h.get('X-ArmGuard-MAC', '') or ''
    ts = h.get('X-ArmGuard-Timestamp', '') or ''
    nonce = h.get('X-ArmGuard-Nonce', '') or ''
    signature = (h.get('X-ArmGuard-Signature', '') or '').lower()

    if not request.is_secure() and not _allow_http():
        raise LocalAuthError(403, 'HTTPS is required for the Local App connection.')
    if not all([key, app_hash, mac_raw, ts, nonce, signature]):
        raise LocalAuthError(401, 'Missing authentication headers.')

    client = next((c for c in LocalClient.objects.filter(api_key_prefix=key[:12])
                   if c.check_api_key(key)), None)
    if client is None:
        raise LocalAuthError(401, 'Invalid API key.')
    if not client.is_active:
        raise LocalAuthError(403, 'This Local App client has been disabled.', client)

    try:
        ts_int = int(ts)
    except ValueError:
        raise LocalAuthError(401, 'Invalid timestamp.', client)
    if abs(time.time() - ts_int) > MAX_CLOCK_SKEW:
        raise LocalAuthError(401, 'Request expired — check that the PC clock is correct.', client)

    expected = sign(key, request.method, request.path, ts, nonce, raw_body(request), app_hash, mac_raw)
    if not hmac.compare_digest(expected, signature):
        raise LocalAuthError(401, 'Invalid request signature.', client)

    if not cache.add(f'agl_nonce:{client.pk}:{nonce}', 1, NONCE_TTL):
        raise LocalAuthError(401, 'Replayed request rejected.', client)

    approved = client.approved_app_hashes()
    if not approved:
        raise LocalAuthError(403, 'No approved app hash is configured for this client in Django Admin.', client)
    if app_hash not in approved:
        raise LocalAuthError(403, f'This Local App build is not approved (app hash {app_hash[:12]}…).', client)

    try:
        mac = normalize_mac(mac_raw)
    except ValidationError:
        raise LocalAuthError(403, 'Invalid MAC address.', client)
    if not client.mac_is_allowed(mac):
        raise LocalAuthError(403, f'This PC ({mac}) is not registered for this Local App client.', client)

    LocalClient.objects.filter(pk=client.pk).update(
        last_seen_at=timezone.now(), last_seen_ip=_client_ip(request), last_seen_mac=mac)
    return client, mac


def local_api(methods=('GET',), log_success=False):
    """Decorator: authenticate, enforce method, log, return JSON errors."""
    def deco(view):
        @csrf_exempt
        @functools.wraps(view)
        def wrapper(request, *args, **kwargs):
            mac_hdr = (request.headers.get('X-ArmGuard-MAC', '') or '')[:40]
            if request.method not in methods:
                return JsonResponse({'error': 'Method not allowed.'}, status=405)
            try:
                client, mac = authenticate(request)
            except LocalAuthError as e:
                LocalAccessLog.objects.create(client=e.client, ip=_client_ip(request), mac=mac_hdr,
                                              path=request.path[:200], success=False, reason=e.reason[:255])
                logger.warning('Local App request denied (%s): %s', request.path, e.reason)
                return JsonResponse({'error': e.reason}, status=e.status)
            request.local_client, request.local_mac = client, mac
            if log_success:
                LocalAccessLog.objects.create(client=client, ip=_client_ip(request), mac=mac,
                                              path=request.path[:200], success=True)
            return view(request, *args, **kwargs)
        return wrapper
    return deco
