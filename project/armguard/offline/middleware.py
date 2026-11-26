"""Offline-node guard + status banner.

* Until the server connection is set up, every page goes to /local/setup/.
* Records are owned by the server: only transaction screens (and login) may save data
  here. Edits to personnel/inventory/users/settings must be made on the server — they
  would be replaced by the next mirror anyway.
* A small status bar shows Online/Offline and how many transactions are waiting.
"""
from django.conf import settings
from django.contrib import messages
from django.shortcuts import redirect
from django.urls import Resolver404, resolve

WRITE_ALLOWED = {'transaction-create', 'transaction-tr-preview', 'login', 'logout',
                 'otp-verify', 'otp-setup', 'serial-capture-init', 'serial-capture-upload',
                 # printing: generating tag / ID-card / QR images only writes image files
                 'generate_item_tags', 'regenerate_item_tag', 'print_item_tags_view',
                 'regenerate_id_card', 'generate_missing_cards', 'print_id_cards_view',
                 'download_back_cards_zip', 'reprint_tr', 'print_transactions'}


class OfflineNodeMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        path = request.path
        static = path.startswith((settings.STATIC_URL, settings.MEDIA_URL, '/local/alive'))
        if not static and not path.startswith('/local/'):
            from .models import SyncConfig
            if not SyncConfig.get().server_url:
                return redirect('offline:setup')
            if request.method == 'POST':
                try:
                    name = resolve(path).url_name
                except Resolver404:
                    name = ''
                if name not in WRITE_ALLOWED:
                    messages.warning(request, 'ARMGUARD Local only records Withdrawals and Returns. '
                                              'Changes to personnel, inventory, users or settings must be '
                                              'made on the ARMGUARD server.')
                    return redirect(request.META.get('HTTP_REFERER') or '/')
        response = self.get_response(request)
        if (not static and response.status_code == 200
                and 'text/html' in response.get('Content-Type', '') and not getattr(response, 'streaming', False)
                and b'</body>' in response.content):
            response.content = response.content.replace(b'</body>', _banner().encode('utf-8') + b'</body>', 1)
            if response.has_header('Content-Length'):
                response['Content-Length'] = str(len(response.content))
        return response


def _banner():
    from .models import PendingTransaction, SyncConfig
    cfg = SyncConfig.get()
    n = PendingTransaction.objects.filter(status='pending').count()
    rej = PendingTransaction.objects.filter(status='rejected').count()
    on = cfg.online
    bg = '#14532d' if on else '#7f1d1d'
    txt = 'Server online' if on else 'Server offline — saving on this PC'
    extra = f' · <b>{n}</b> waiting to sync' if n else ' · all synced'
    if rej:
        extra += f' · <span style="color:#fca5a5"><b>{rej}</b> rejected</span>'
    return (f'<a href="/local/" title="ARMGUARD Local — sync status" style="position:fixed;right:14px;bottom:14px;'
            f'z-index:99999;background:{bg};color:#fff;font:600 12px Segoe UI,Arial,sans-serif;padding:7px 12px;'
            f'border-radius:999px;box-shadow:0 4px 14px rgba(0,0,0,.4);text-decoration:none">'
            f'&#9679; LOCAL · {txt}{extra}</a>')
