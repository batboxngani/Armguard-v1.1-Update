import threading

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, HttpResponseForbidden
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from .crypto import protect
from .models import PendingTransaction, SyncConfig
from . import sync as _sync


def alive(request):
    return HttpResponse('armguard-local')


def _staff(u):
    return u.is_authenticated and (u.is_staff or u.is_superuser)


def setup(request):
    cfg = SyncConfig.get()
    first_run = not get_user_model().objects.exists()
    if not first_run and not _staff(request.user):
        return redirect(f'/accounts/login/?next=/local/setup/')
    error = ''
    if request.method == 'POST':
        url = request.POST.get('server_url', '').strip().rstrip('/')
        if not url.startswith(('https://', 'http://')):
            error = 'Server URL must start with https:// (or http:// for testing).'
        else:
            cfg.server_url = url
            cfg.ca_file = request.POST.get('ca_file', '').strip()
            if request.POST.get('api_key', '').strip():
                cfg.api_key_enc = protect(request.POST['api_key'].strip())
            cfg.save()
            _sync.sync_once(force_pull=True)
            cfg.refresh_from_db()
            if cfg.online and cfg.mirrored_at:
                messages.success(request, 'Connected. Server data downloaded — log in with your ARMGUARD account.')
                return redirect('/accounts/login/?next=/dashboard/' if first_run else '/local/')
            error = cfg.last_error or 'Could not connect.'
    return render(request, 'offline/setup.html', {
        'cfg': cfg, 'error': error, 'first_run': first_run, 'mac': _sync.MAC, 'app_hash': _sync._hash()})


@login_required
def status(request):
    cfg = SyncConfig.get()
    rows = PendingTransaction.objects.order_by('-created_at')[:300]
    counts = {s: PendingTransaction.objects.filter(status=s).count() for s in ('pending', 'accepted', 'rejected')}
    return render(request, 'offline/status.html', {
        'cfg': cfg, 'rows': rows, 'counts': counts, 'mac': _sync.MAC, 'app_hash': _sync._hash(),
        'is_staff': _staff(request.user)})


@login_required
@require_POST
def sync_now(request):
    _sync.sync_once(force_pull=True)
    cfg = SyncConfig.get()
    if cfg.online:
        messages.success(request, 'Synced with the server.')
    else:
        messages.warning(request, cfg.last_error or 'Server not reachable — transactions stay saved on this PC.')
    return redirect('offline:status')


@login_required
@require_POST
def quit_app(request):
    if not _staff(request.user):
        return HttpResponseForbidden('Only administrators can stop ARMGUARD Local.')
    import os
    threading.Timer(0.5, lambda: os._exit(0)).start()   # works for the script and the installed .exe
    return HttpResponse('<p style="font-family:sans-serif">ARMGUARD Local has stopped. Transactions waiting '
                        'to sync are kept and will be sent the next time it starts. You can close this tab.</p>')


def media_file(request, path):
    """Serve a media file; if this PC doesn't have it yet, fetch it from the server once.

    Item tags, QR codes, ID cards and photos live on the server. They are downloaded on
    first use and kept in %LOCALAPPDATA%\\ARMGUARD Local\\media, so they also show offline.
    """
    import mimetypes
    import os
    from urllib.parse import quote
    from django.conf import settings
    from django.http import FileResponse, Http404
    if not request.user.is_authenticated:
        raise Http404
    rel = path.replace('\\', '/').lstrip('/')
    if '..' in rel.split('/'):
        raise Http404
    root = os.path.realpath(str(settings.MEDIA_ROOT))
    full = os.path.realpath(os.path.join(root, rel))
    if not full.startswith(root + os.sep):
        raise Http404
    if not os.path.isfile(full):
        try:
            data = _sync.request('GET', 'media/?path=' + quote(rel), timeout=20, raw=True)
        except Exception:
            raise Http404('Not on this PC yet and the server is not reachable.')
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, 'wb') as f:
            f.write(data)
    return FileResponse(open(full, 'rb'), content_type=mimetypes.guess_type(full)[0] or 'application/octet-stream')
