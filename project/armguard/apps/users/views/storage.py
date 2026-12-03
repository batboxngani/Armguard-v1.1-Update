"""Storage/disk usage reporting and orphaned-media cleanup.

Split from the monolithic views.py (ARCH-01 fix).
"""
import os
import shutil

from django.conf import settings as django_settings
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.views.decorators.http import require_POST
from armguard.apps.personnel.models import Personnel
# H1 FIX: Import per-module permission helpers for user management.
from armguard.utils.permissions import is_admin as _is_admin

User = get_user_model()


# ---------------------------------------------------------------------------
# Storage status JSON (admin-only)
# ---------------------------------------------------------------------------

def _dir_size(path):
    """Return total size in bytes of all files under *path* (non-recursive)."""
    total = 0
    try:
        with os.scandir(path) as it:
            for entry in it:
                try:
                    if entry.is_file(follow_symlinks=False):
                        total += entry.stat(follow_symlinks=False).st_size
                except OSError:
                    pass
    except OSError:
        pass
    return total


def _file_size(field_file):
    """Safely return the size in bytes of a FieldFile. 0 if missing/unreadable."""
    try:
        if field_file and field_file.name:
            return field_file.size
    except (OSError, ValueError):
        pass
    return 0


def _path_size(path):
    """Return size of a plain path string. 0 if missing."""
    try:
        return os.path.getsize(str(path))
    except OSError:
        return 0


def _fmt(size_bytes):
    for unit in ('B', 'KB', 'MB', 'GB'):
        if size_bytes < 1024:
            return f'{size_bytes:.1f} {unit}'
        size_bytes /= 1024
    return f'{size_bytes:.1f} GB'


def _per_record_storage(media_root):
    """Return per-record storage breakdown for Personnel, Pistols, and Rifles."""
    from armguard.apps.personnel.models import Personnel
    from armguard.apps.inventory.models import Pistol, Rifle

    id_cards_dir = os.path.join(str(media_root), 'personnel_id_cards')

    # ── Personnel ─────────────────────────────────────────────────────────────
    personnel_rows = []
    for p in Personnel.objects.only(
        'Personnel_ID', 'rank', 'first_name', 'last_name',
        'personnel_image', 'qr_code_image',
    ):
        size = (
            _file_size(p.personnel_image) +
            _file_size(p.qr_code_image) +
            _path_size(os.path.join(id_cards_dir, f'{p.Personnel_ID}.png')) +
            _path_size(os.path.join(id_cards_dir, f'{p.Personnel_ID}_front.png')) +
            _path_size(os.path.join(id_cards_dir, f'{p.Personnel_ID}_back.png'))
        )
        name = f'{p.rank} {p.first_name} {p.last_name}'.strip()
        personnel_rows.append({'id': p.Personnel_ID, 'name': name, 'size_bytes': size, 'size': _fmt(size)})

    personnel_rows.sort(key=lambda r: r['size_bytes'], reverse=True)
    p_total = sum(r['size_bytes'] for r in personnel_rows)
    p_avg   = (p_total // len(personnel_rows)) if personnel_rows else 0

    # ── Pistols ───────────────────────────────────────────────────────────────
    pistol_rows = []
    for item in Pistol.objects.only('item_id', 'serial_number', 'serial_image', 'qr_code_image', 'item_tag'):
        size = _file_size(item.serial_image) + _file_size(item.qr_code_image) + _file_size(item.item_tag)
        pistol_rows.append({'id': item.item_id, 'name': item.item_id, 'size_bytes': size, 'size': _fmt(size)})

    pistol_rows.sort(key=lambda r: r['size_bytes'], reverse=True)
    pi_total = sum(r['size_bytes'] for r in pistol_rows)
    pi_avg   = (pi_total // len(pistol_rows)) if pistol_rows else 0

    # ── Rifles ────────────────────────────────────────────────────────────────
    rifle_rows = []
    for item in Rifle.objects.only('item_id', 'serial_number', 'serial_image', 'qr_code_image', 'item_tag'):
        size = _file_size(item.serial_image) + _file_size(item.qr_code_image) + _file_size(item.item_tag)
        rifle_rows.append({'id': item.item_id, 'name': item.item_id, 'size_bytes': size, 'size': _fmt(size)})

    rifle_rows.sort(key=lambda r: r['size_bytes'], reverse=True)
    ri_total = sum(r['size_bytes'] for r in rifle_rows)
    ri_avg   = (ri_total // len(rifle_rows)) if rifle_rows else 0

    return {
        'personnel': {
            'total': _fmt(p_total), 'total_bytes': p_total,
            'avg': _fmt(p_avg), 'count': len(personnel_rows),
            'rows': personnel_rows,
        },
        'pistols': {
            'total': _fmt(pi_total), 'total_bytes': pi_total,
            'avg': _fmt(pi_avg), 'count': len(pistol_rows),
            'rows': pistol_rows,
        },
        'rifles': {
            'total': _fmt(ri_total), 'total_bytes': ri_total,
            'avg': _fmt(ri_avg), 'count': len(rifle_rows),
            'rows': rifle_rows,
        },
    }


@login_required
def storage_status_json(request):
    if not _is_admin(request.user):
        return JsonResponse({'error': 'Forbidden'}, status=403)

    # ── Disk usage ────────────────────────────────────────────────────────────
    media_root = django_settings.MEDIA_ROOT
    try:
        du = shutil.disk_usage(media_root)
        disk = {
            'total_bytes': du.total,
            'used_bytes':  du.used,
            'free_bytes':  du.free,
            'total':       _fmt(du.total),
            'used':        _fmt(du.used),
            'free':        _fmt(du.free),
            'used_pct':    round(du.used / du.total * 100, 1) if du.total else 0,
        }
    except OSError:
        disk = {}

    # ── Media folder breakdown ────────────────────────────────────────────────
    media_folders = [
        ('Personnel Images',     'personnel_images'),
        ('Personnel ID Cards',   'personnel_id_cards'),
        ('QR — Personnel',       'qr_code_images_personnel'),
        ('QR — Pistol',          'qr_code_images_pistol'),
        ('QR — Rifle',           'qr_code_images_rifle'),
        ('Serial Images — Pistol','serial_images_pistol'),
        ('Serial Images — Rifle', 'serial_images_rifle'),
        ('Item ID Tags',         'item_id_tags'),
        ('TR PDF',               'TR_PDF'),
    ]
    folders = []
    for label, rel in media_folders:
        path = media_root / rel if hasattr(media_root, '__truediv__') else os.path.join(str(media_root), rel)
        size = _dir_size(path)
        try:
            count = len([e for e in os.scandir(path) if e.is_file()])
        except OSError:
            count = 0
        folders.append({'label': label, 'size_bytes': size, 'size': _fmt(size), 'files': count})

    # ── Database sizes ────────────────────────────────────────────────────────
    db_path = django_settings.DATABASES['default'].get('NAME', '')
    try:
        db_bytes = os.path.getsize(str(db_path))
        db_size  = _fmt(db_bytes)
    except OSError:
        db_bytes = 0
        db_size  = '—'

    # ── Record counts ─────────────────────────────────────────────────────────
    User = get_user_model()
    try:
        from armguard.apps.inventory.models import Pistol, Rifle, Magazine, Ammunition, Accessory
        from armguard.apps.transactions.models import Transaction
        records = [
            {'label': 'Personnel',    'count': Personnel.objects.count()},
            {'label': 'Pistols',      'count': Pistol.objects.count()},
            {'label': 'Rifles',       'count': Rifle.objects.count()},
            {'label': 'Magazines',    'count': Magazine.objects.count()},
            {'label': 'Ammunition',   'count': Ammunition.objects.count()},
            {'label': 'Accessories',  'count': Accessory.objects.count()},
            {'label': 'Transactions', 'count': Transaction.objects.count()},
            {'label': 'Users',        'count': User.objects.count()},
        ]
    except Exception:
        records = []

    return JsonResponse({
        'disk':       disk,
        'folders':    folders,
        'db':         {'size': db_size, 'size_bytes': db_bytes},
        'records':    records,
        'per_record': _per_record_storage(media_root),
    })


@require_POST
def cleanup_orphaned_personnel_media(request):
    """Delete personnel media files on disk that have no matching Personnel record."""
    if not _is_admin(request.user):
        return JsonResponse({'error': 'Forbidden'}, status=403)

    media_root = str(django_settings.MEDIA_ROOT)
    existing_ids = set(Personnel.objects.values_list('Personnel_ID', flat=True))

    removed = []

    # ── Personnel images  ( IMG_<last>_<ID>.jpeg ) ────────────────────────────
    img_dir = os.path.join(media_root, 'personnel_images')
    if os.path.isdir(img_dir):
        for entry in os.scandir(img_dir):
            if not entry.is_file():
                continue
            # filename is IMG_<LastName>_<PersonnelID>.jpeg
            name = entry.name
            # extract ID: last segment before extension after last underscore
            stem = os.path.splitext(name)[0]          # e.g. IMG_SMITH_PAF-001
            parts = stem.split('_')
            pid = parts[-1] if len(parts) >= 2 else None
            if pid and pid not in existing_ids:
                try:
                    os.remove(entry.path)
                    removed.append(f'personnel_images/{name}')
                except OSError:
                    pass

    # ── QR images  ( <ID>_qr.png or <ID>.png ) ───────────────────────────────
    qr_dir = os.path.join(media_root, 'qr_code_images_personnel')
    if os.path.isdir(qr_dir):
        for entry in os.scandir(qr_dir):
            if not entry.is_file():
                continue
            stem = os.path.splitext(entry.name)[0]
            # strip common suffixes to recover the Personnel_ID
            pid = stem.replace('_qr', '')
            if pid not in existing_ids:
                try:
                    os.remove(entry.path)
                    removed.append(f'qr_code_images_personnel/{entry.name}')
                except OSError:
                    pass

    # ── ID cards  ( <ID>.png / <ID>_front.png / <ID>_back.png ) ─────────────
    card_dir = os.path.join(media_root, 'personnel_id_cards')
    if os.path.isdir(card_dir):
        for entry in os.scandir(card_dir):
            if not entry.is_file():
                continue
            stem = os.path.splitext(entry.name)[0]    # e.g. PAF-001_front
            # strip _front / _back suffix to get the ID
            pid = stem.replace('_front', '').replace('_back', '')
            # skip preview files (named preview_<hex>)
            if stem.startswith('preview_'):
                continue
            if pid not in existing_ids:
                try:
                    os.remove(entry.path)
                    removed.append(f'personnel_id_cards/{entry.name}')
                except OSError:
                    pass

    return JsonResponse({'removed': len(removed), 'files': removed})
