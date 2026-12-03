"""System settings, personnel group/squadron, transaction purpose management,
data truncation, and manual backup views.

Split from the monolithic views.py (ARCH-01 fix).
"""
import logging

from django.contrib.auth import get_user_model
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib import messages
from django.views import View
from django.shortcuts import redirect, render, get_object_or_404
from django.http import JsonResponse
from django.views.decorators.http import require_POST
from django.conf import settings as django_settings
from django.contrib.auth.decorators import login_required
from ..models import AuditLog, _get_client_ip, _get_user_agent, log_system_event
from armguard.apps.personnel.models import Personnel, PersonnelGroup, PersonnelSquadron

_logger = logging.getLogger(__name__)

User = get_user_model()


# ── System Settings (superuser-only) ──────────────────────────────────────────

class SystemSettingsView(LoginRequiredMixin, View):
    template_name = 'users/settings.html'

    def _guard(self, request):
        if not request.user.is_superuser:
            messages.error(request, 'Access denied.')
            return redirect('dashboard')

    def get(self, request):
        resp = self._guard(request)
        if resp:
            return resp
        from ..models import SystemSettings
        from django_otp.plugins.otp_totp.models import TOTPDevice
        s = SystemSettings.get()
        total_users   = User.objects.filter(is_active=True).count()
        enrolled_pks  = set(TOTPDevice.objects.filter(confirmed=True).values_list('user_id', flat=True))
        users_with_2fa    = len(enrolled_pks)
        users_without_2fa = max(0, total_users - users_with_2fa)
        non_super_users = (
            User.objects.filter(is_active=True, is_superuser=False)
            .select_related('profile')
            .order_by('username')
        )
        from armguard.apps.transactions.models import TransactionPurpose
        _all_purposes = list(TransactionPurpose.objects.order_by('order', 'name'))
        purpose_visibility_rows = []   # retired — replaced by the dynamic TransactionPurpose card
        auto_consumable_rows    = []   # retired
        from django.db.models import Count, Value, IntegerField, Subquery, OuterRef
        from django.db.models.functions import Coalesce
        personnel_groups = PersonnelGroup.objects.annotate(
            personnel_count=Coalesce(
                Subquery(
                    Personnel.objects.filter(group=OuterRef('name'))
                        .values('group')
                        .annotate(c=Count('group'))
                        .values('c')[:1],
                    output_field=IntegerField(),
                ),
                Value(0),
            )
        )
        personnel_squadrons = PersonnelSquadron.objects.annotate(
            personnel_count=Coalesce(
                Subquery(
                    Personnel.objects.filter(squadron=OuterRef('name'))
                        .values('squadron')
                        .annotate(c=Count('squadron'))
                        .values('c')[:1],
                    output_field=IntegerField(),
                ),
                Value(0),
            )
        )
        return render(request, self.template_name, {
            's':                       s,
            'total_users':             total_users,
            'users_with_2fa':          users_with_2fa,
            'users_without_2fa':       users_without_2fa,
            'non_super_users':         non_super_users,
            'enrolled_2fa_ids':        enrolled_pks,
            'purpose_visibility_rows': purpose_visibility_rows,
            'auto_consumable_rows':    auto_consumable_rows,
            'all_purposes':            _all_purposes,
            'personnel_groups':        personnel_groups,
            'personnel_squadrons':     personnel_squadrons,
        })

    def post(self, request):
        resp = self._guard(request)
        if resp:
            return resp
        from ..models import SystemSettings
        obj = SystemSettings.get()
        obj.commander_name        = request.POST.get('commander_name', '').strip()
        obj.commander_rank        = request.POST.get('commander_rank', '').strip()
        obj.commander_branch      = request.POST.get('commander_branch', 'PAF').strip()
        obj.commander_designation = request.POST.get('commander_designation', 'Squadron Commander').strip()
        obj.armorer_branch        = request.POST.get('armorer_branch', 'PAF').strip()
        obj.unit_name             = request.POST.get('unit_name', '').strip()
        try:
            obj.pistol_magazine_max_qty = int(request.POST.get('pistol_magazine_max_qty', 4))
        except (ValueError, TypeError):
            obj.pistol_magazine_max_qty = 4
        rifle_val = request.POST.get('rifle_magazine_max_qty', '').strip()
        obj.rifle_magazine_max_qty = int(rifle_val) if rifle_val.isdigit() else None
        # Security fields
        obj.mfa_required = 'mfa_required' in request.POST
        try:
            min_len = int(request.POST.get('password_min_length', 8))
            obj.password_min_length = max(1, min(128, min_len))
        except (ValueError, TypeError):
            obj.password_min_length = 8
        try:
            hist = int(request.POST.get('password_history_count', 5))
            obj.password_history_count = max(0, min(20, hist))
        except (ValueError, TypeError):
            obj.password_history_count = 5
        # Per-role idle session timeouts (UI submits minutes; DB stores seconds)
        _timeout_fields = {
            'timeout_system_admin':    30,
            'timeout_admin_view_only': 30,
            'timeout_admin_edit_add':  30,
            'timeout_armorer':         60,
            'timeout_superuser':        0,
        }
        for field, default in _timeout_fields.items():
            try:
                minutes = int(request.POST.get(field, default))
                setattr(obj, field, max(0, minutes) * 60)
            except (ValueError, TypeError):
                setattr(obj, field, default * 60)
        # Branding — logo upload / clear
        if request.POST.get('clear_app_logo') and obj.app_logo:
            obj.app_logo.delete(save=False)
            obj.app_logo = None
        elif request.FILES.get('app_logo'):
            _logo_file = request.FILES['app_logo']
            # Validate size (2 MB cap) and content (magic-byte check via Pillow).
            _LOGO_MAX_BYTES = 2 * 1024 * 1024
            if _logo_file.size > _LOGO_MAX_BYTES:
                messages.error(request, 'Logo file too large (max 2 MB).')
                return redirect('system-settings')
            try:
                from PIL import Image as _PilImg
                _pil = _PilImg.open(_logo_file)
                if _pil.format not in ('JPEG', 'PNG', 'GIF', 'WEBP'):
                    raise ValueError('unsupported format')
                _pil.verify()
                _logo_file.seek(0)
            except Exception:
                messages.error(request, 'Logo must be a valid image file (JPEG, PNG, GIF, or WebP).')
                return redirect('system-settings')
            if obj.app_logo:
                obj.app_logo.delete(save=False)
            obj.app_logo = _logo_file
        # ── TR / PAR defaults ─────────────────────────────────────────────────
        try:
            obj.tr_default_return_hours = max(1, int(request.POST.get('tr_default_return_hours', 24)))
        except (ValueError, TypeError):
            obj.tr_default_return_hours = 24
        obj.require_par_document = 'require_par_document' in request.POST
        _dit = request.POST.get('default_issuance_type', 'TR (Temporary Receipt)')
        obj.default_issuance_type = _dit if _dit in (
            'TR (Temporary Receipt)', 'PAR (Property Acknowledgement Receipt)'
        ) else 'TR (Temporary Receipt)'

        # ── Accessory max quantities ──────────────────────────────────────────
        _max_fields = {
            'max_pistol_holster_qty': 1,
            'max_magazine_pouch_qty': 3,
            'max_rifle_sling_qty':    1,
            'max_bandoleer_qty':      1,
        }
        for field, default in _max_fields.items():
            try:
                setattr(obj, field, max(0, int(request.POST.get(field, default))))
            except (ValueError, TypeError):
                setattr(obj, field, default)

        obj.save()
        messages.success(request, 'System settings saved.')
        return redirect('system-settings')


# ── Manual Backup (Settings page) ────────────────────────────────────────────

_EXTERNAL_MOUNT = '/mnt/backup'
_EXTERNAL_DIR   = '/mnt/backup/armguard'

@login_required
@require_POST
def manual_backup(request):
    """Full backup: DB + media + .env + external drive sync — mirrors backup.sh steps 1-4."""
    if not request.user.is_superuser:
        return JsonResponse({'ok': False, 'error': 'Access denied.'}, status=403)

    import tarfile as _tarfile
    import shutil as _shutil
    import subprocess as _sp
    from pathlib import Path as _Path
    from io import StringIO as _StringIO
    from django.core.management import call_command as _call_command
    from django.utils import timezone as _tz

    stamp = _tz.localtime().strftime('%Y%m%d_%H%M%S')

    # Match backup.sh: prefer /var/backups/armguard/<stamp>/, fall back to
    # <deploy_root>/backups/<stamp>/ (used in development / Windows).
    _preferred = _Path('/var/backups/armguard')
    _fallback  = _Path(django_settings.BASE_DIR).parent / 'backups'
    try:
        _preferred.mkdir(parents=True, exist_ok=True)
        _preferred.chmod(0o700)
        backup_dir = _preferred / stamp
    except OSError:
        backup_dir = _fallback / stamp
    backup_dir.mkdir(parents=True, exist_ok=True)

    steps = []
    overall_ok = True

    # ── Step 1: SQLite / PostgreSQL DB via db_backup management command ────
    try:
        buf = _StringIO()
        _call_command('db_backup', output=str(backup_dir), keep=9999,
                      stdout=buf, stderr=buf)
        db_files = sorted(backup_dir.glob('armguard_backup_*'))
        db_size  = f'{db_files[-1].stat().st_size // 1024} KB' if db_files else ''
        steps.append({
            'name': 'Database',
            'ok': True,
            'detail': db_files[-1].name if db_files else 'backup created',
            'size': db_size,
        })
    except Exception as exc:
        steps.append({'name': 'Database', 'ok': False, 'detail': str(exc), 'size': ''})
        overall_ok = False

    # ── Step 2: Media directory (user-uploaded files) ──────────────────────
    media_root = _Path(django_settings.MEDIA_ROOT)
    if media_root.exists() and any(media_root.iterdir()):
        try:
            archive = backup_dir / f'media_{stamp}.tar.gz'
            with _tarfile.open(archive, 'w:gz') as tar:
                tar.add(media_root, arcname='media')
            size_mb = archive.stat().st_size / (1024 * 1024)
            steps.append({
                'name': 'Media',
                'ok': True,
                'detail': archive.name,
                'size': f'{size_mb:.1f} MB',
            })
        except Exception as exc:
            steps.append({'name': 'Media', 'ok': False, 'detail': str(exc), 'size': ''})
            overall_ok = False
    else:
        steps.append({
            'name': 'Media',
            'ok': True,
            'detail': 'Skipped — media directory is empty',
            'size': '',
        })

    # ── Step 3: .env file ─────────────────────────────────────────────────
    env_file = _Path(django_settings.BASE_DIR).parent / '.env'
    if env_file.exists():
        try:
            env_dest = backup_dir / f'env_{stamp}.env'
            _shutil.copy2(env_file, env_dest)
            env_dest.chmod(0o600)
            steps.append({
                'name': '.env',
                'ok': True,
                'detail': env_dest.name,
                'size': f'{env_dest.stat().st_size} B',
            })
        except Exception as exc:
            # .env failure is non-fatal (warns but keeps overall_ok)
            steps.append({'name': '.env', 'ok': False, 'detail': str(exc), 'size': ''})
    else:
        steps.append({
            'name': '.env',
            'ok': True,
            'detail': 'Skipped — .env not found at expected path',
            'size': '',
        })

    # ── Step 4: External drive sync (mirrors backup.sh rsync step) ────────
    ext_mount = _Path(_EXTERNAL_MOUNT)
    try:
        _is_mounted = ext_mount.is_mount()
    except OSError:
        _is_mounted = False

    if _is_mounted:
        ext_dest = _Path(_EXTERNAL_DIR) / stamp
        try:
            ext_dest.mkdir(parents=True, exist_ok=True)
            # Prefer rsync (atomic, incremental); fall back to shutil.copytree
            _rsync = _shutil.which('rsync')
            if _rsync:
                result = _sp.run(
                    [_rsync, '-a', f'{backup_dir}/', f'{ext_dest}/'],
                    capture_output=True, text=True, timeout=300,
                )
                if result.returncode != 0:
                    raise RuntimeError(result.stderr.strip() or 'rsync exited non-zero')
            else:
                _shutil.copytree(str(backup_dir), str(ext_dest), dirs_exist_ok=True)

            # Compute synced size
            ext_bytes = sum(f.stat().st_size for f in ext_dest.rglob('*') if f.is_file())
            ext_size  = (f'{ext_bytes / (1024*1024):.1f} MB'
                         if ext_bytes >= 1024*1024 else f'{ext_bytes // 1024} KB')

            # Report free space remaining on external drive
            _stat = _shutil.disk_usage(_EXTERNAL_MOUNT)
            free_gb = _stat.free / (1024 ** 3)

            steps.append({
                'name': 'External Drive',
                'ok': True,
                'detail': f'{_EXTERNAL_DIR}/{stamp}  ({free_gb:.1f} GB free)',
                'size': ext_size,
            })
        except Exception as exc:
            # External sync failure is non-fatal — local backup is still good
            steps.append({
                'name': 'External Drive',
                'ok': False,
                'detail': str(exc),
                'size': '',
            })
    else:
        steps.append({
            'name': 'External Drive',
            'ok': None,   # None = skipped (not an error)
            'detail': f'Not mounted at {_EXTERNAL_MOUNT} — skipped',
            'size': '',
        })

    # ── Total size ────────────────────────────────────────────────────────
    total_bytes = sum(f.stat().st_size for f in backup_dir.rglob('*') if f.is_file())
    if total_bytes >= 1024 * 1024:
        total_size = f'{total_bytes / (1024 * 1024):.1f} MB'
    else:
        total_size = f'{total_bytes // 1024} KB'

    ok_steps = [s['name'] for s in steps if s['ok']]
    log_system_event(
        'BACKUP', 'manual_backup',
        message=(
            f'Manual backup triggered by {request.user.username}. '
            f'Steps OK: {ok_steps}. Total: {total_size}. '
            f'External drive: {"synced" if _is_mounted else "not mounted"}.'
        ),
    )

    return JsonResponse({
        'ok': overall_ok,
        'stamp': stamp,
        'total_size': total_size,
        'external_mounted': _is_mounted,
        'steps': steps,
    })


# ── Personnel Group management (Settings page) ───────────────────────────────

def _group_guard(request):
    """Return None if superuser, else a redirect."""
    if not request.user.is_authenticated or not request.user.is_superuser:
        messages.error(request, 'Access denied.')
        return redirect('dashboard')


@login_required
@require_POST
def group_add(request):
    resp = _group_guard(request)
    if resp:
        return resp
    name = request.POST.get('name', '').strip()
    if not name:
        messages.error(request, 'Group name cannot be empty.')
        return redirect('system-settings')
    if len(name) > 50:
        messages.error(request, 'Group name must be 50 characters or fewer.')
        return redirect('system-settings')
    _, created = PersonnelGroup.objects.get_or_create(
        name=name,
        defaults={'order': PersonnelGroup.objects.count()},
    )
    if created:
        messages.success(request, f'Group "{name}" added.')
    else:
        messages.warning(request, f'Group "{name}" already exists.')
    return redirect('system-settings')


@login_required
@require_POST
def group_rename(request, pk):
    resp = _group_guard(request)
    if resp:
        return resp
    group = get_object_or_404(PersonnelGroup, pk=pk)
    new_name = request.POST.get('name', '').strip()
    if not new_name:
        messages.error(request, 'Group name cannot be empty.')
        return redirect('system-settings')
    if len(new_name) > 50:
        messages.error(request, 'Group name must be 50 characters or fewer.')
        return redirect('system-settings')
    if PersonnelGroup.objects.filter(name=new_name).exclude(pk=pk).exists():
        messages.error(request, f'A group named "{new_name}" already exists.')
        return redirect('system-settings')
    old_name = group.name
    from django.db import transaction
    with transaction.atomic():
        Personnel.objects.filter(group=old_name).update(group=new_name)
        group.name = new_name
        group.save()
    messages.success(request, f'Group renamed from "{old_name}" to "{new_name}".')
    return redirect('system-settings')


@login_required
@require_POST
def group_delete(request, pk):
    resp = _group_guard(request)
    if resp:
        return resp
    group = get_object_or_404(PersonnelGroup, pk=pk)
    count = Personnel.objects.filter(group=group.name).count()
    if count > 0:
        messages.error(
            request,
            f'Cannot delete "{group.name}" — {count} personnel member{"s" if count != 1 else ""} '
            f'still assigned to this group. Reassign them first.'
        )
        return redirect('system-settings')
    group.delete()
    messages.success(request, f'Group "{group.name}" deleted.')
    return redirect('system-settings')


# ── Personnel Squadron management (Settings page) ─────────────────────────────

@login_required
@require_POST
def squadron_add(request):
    resp = _group_guard(request)
    if resp:
        return resp
    name = request.POST.get('name', '').strip()
    if not name:
        messages.error(request, 'Squadron name cannot be empty.')
        return redirect('system-settings')
    if len(name) > 50:
        messages.error(request, 'Squadron name must be 50 characters or fewer.')
        return redirect('system-settings')
    _, created = PersonnelSquadron.objects.get_or_create(
        name=name,
        defaults={'order': PersonnelSquadron.objects.count()},
    )
    if created:
        messages.success(request, f'Squadron "{name}" added.')
    else:
        messages.warning(request, f'Squadron "{name}" already exists.')
    return redirect('system-settings')


@login_required
@require_POST
def squadron_rename(request, pk):
    resp = _group_guard(request)
    if resp:
        return resp
    squadron = get_object_or_404(PersonnelSquadron, pk=pk)
    new_name = request.POST.get('name', '').strip()
    if not new_name:
        messages.error(request, 'Squadron name cannot be empty.')
        return redirect('system-settings')
    if len(new_name) > 50:
        messages.error(request, 'Squadron name must be 50 characters or fewer.')
        return redirect('system-settings')
    if PersonnelSquadron.objects.filter(name=new_name).exclude(pk=pk).exists():
        messages.error(request, f'A squadron named "{new_name}" already exists.')
        return redirect('system-settings')
    old_name = squadron.name
    from django.db import transaction
    with transaction.atomic():
        Personnel.objects.filter(squadron=old_name).update(squadron=new_name)
        squadron.name = new_name
        squadron.save()
    messages.success(request, f'Squadron renamed from "{old_name}" to "{new_name}".')
    return redirect('system-settings')


@login_required
@require_POST
def squadron_delete(request, pk):
    resp = _group_guard(request)
    if resp:
        return resp
    squadron = get_object_or_404(PersonnelSquadron, pk=pk)
    count = Personnel.objects.filter(squadron=squadron.name).count()
    if count > 0:
        messages.error(
            request,
            f'Cannot delete "{squadron.name}" — {count} personnel member{"s" if count != 1 else ""} '
            f'still assigned to this squadron. Reassign them first.'
        )
        return redirect('system-settings')
    squadron.delete()
    messages.success(request, f'Squadron "{squadron.name}" deleted.')
    return redirect('system-settings')


# ── Transaction Purpose management (Settings page — superuser only) ──────────

@login_required
@require_POST
def purpose_add(request):
    """Add a new TransactionPurpose."""
    if not request.user.is_superuser:
        messages.error(request, 'Access denied.')
        return redirect('system-settings')
    from armguard.apps.transactions.models import TransactionPurpose
    name = request.POST.get('name', '').strip()
    hotkey = request.POST.get('hotkey', '').strip()[:20]
    if not name:
        messages.error(request, 'Purpose name cannot be empty.')
        return redirect('system-settings')
    if len(name) > 100:
        messages.error(request, 'Purpose name must be 100 characters or fewer.')
        return redirect('system-settings')
    if TransactionPurpose.objects.filter(name=name).exists():
        messages.warning(request, f'A purpose named "{name}" already exists.')
        return redirect('system-settings')
    order = TransactionPurpose.objects.count() * 10 + 10
    tp = TransactionPurpose.objects.create(name=name, hotkey=hotkey, order=order)
    messages.success(request, f'Purpose "{tp.name}" added.')
    return redirect('system-settings')


@login_required
@require_POST
def purpose_edit(request, pk):
    """Update a TransactionPurpose's name, hotkey, flags, and loadout quantities."""
    if not request.user.is_superuser:
        messages.error(request, 'Access denied.')
        return redirect('system-settings')
    from armguard.apps.transactions.models import TransactionPurpose
    tp = get_object_or_404(TransactionPurpose, pk=pk)

    name = request.POST.get('name', '').strip()
    if not name:
        messages.error(request, 'Purpose name cannot be empty.')
        return redirect('system-settings')
    if len(name) > 100:
        messages.error(request, 'Purpose name must be 100 characters or fewer.')
        return redirect('system-settings')
    if TransactionPurpose.objects.filter(name=name).exclude(pk=pk).exists():
        messages.error(request, f'A purpose named "{name}" already exists.')
        return redirect('system-settings')

    tp.name            = name
    tp.hotkey          = request.POST.get('hotkey', '').strip()[:20]
    tp.is_active       = 'is_active' in request.POST
    tp.is_others_type  = 'is_others_type' in request.POST
    tp.show_pistol     = 'show_pistol' in request.POST
    tp.show_rifle      = 'show_rifle' in request.POST
    tp.auto_consumables = 'auto_consumables' in request.POST
    tp.auto_accessories = 'auto_accessories' in request.POST
    tp.auto_print_tr   = 'auto_print_tr' in request.POST

    # Guard: at least one weapon must be enabled for an active purpose
    if tp.is_active and not tp.show_pistol and not tp.show_rifle:
        messages.error(request, f'"{tp.name}" must have at least one weapon (Pistol or Rifle) enabled.')
        return redirect('system-settings')

    _int_fields = [
        'holster_qty', 'mag_pouch_qty', 'pistol_mag_qty', 'pistol_ammo_qty',
        'rifle_sling_qty', 'rifle_short_mag_qty', 'rifle_long_mag_qty',
        'rifle_ammo_qty', 'bandoleer_qty', 'order',
    ]
    for field in _int_fields:
        try:
            setattr(tp, field, max(0, int(request.POST.get(field, 0))))
        except (ValueError, TypeError):
            pass

    tp.save()
    messages.success(request, f'Purpose "{tp.name}" updated.')
    return redirect('system-settings')


@login_required
@require_POST
def purpose_delete(request, pk):
    """Delete a TransactionPurpose if it has no linked transactions."""
    if not request.user.is_superuser:
        messages.error(request, 'Access denied.')
        return redirect('system-settings')
    from armguard.apps.transactions.models import TransactionPurpose, Transaction
    tp = get_object_or_404(TransactionPurpose, pk=pk)
    # Count transactions that used this purpose name
    count = Transaction.objects.filter(purpose=tp.name).count()
    if count > 0:
        messages.error(
            request,
            f'Cannot delete "{tp.name}" — {count} transaction{"s" if count != 1 else ""} '
            f'use this purpose. Deactivate it instead.'
        )
        return redirect('system-settings')
    tp.delete()
    messages.success(request, f'Purpose "{tp.name}" deleted.')
    return redirect('system-settings')


# ── Data Truncation (superuser-only) ──────────────────────────────────────────

@login_required
@require_POST
def truncate_data(request):
    """
    Truncate selected data tables.  Superuser-only.
    Supported targets (via POST checkbox 'truncate_<name>'):
      - transaction_logs  → TransactionLogs
      - transactions      → Transaction
      - snapshots         → AnalyticsSnapshot
    """
    if not request.user.is_superuser:
        messages.error(request, 'Only superusers can perform data truncation.')
        return redirect('system-settings')

    confirm = request.POST.get('confirm_truncate', '').strip()
    if confirm != 'TRUNCATE':
        messages.error(request, 'Confirmation text did not match. Nothing was deleted.')
        return redirect('system-settings')

    from armguard.apps.transactions.models import Transaction, TransactionLogs
    from armguard.apps.inventory.models import AnalyticsSnapshot, Rifle, Pistol
    from armguard.apps.personnel.models import Personnel
    from django.db import connection as _db_conn

    # All Personnel columns that hold transaction-derived ISSUED state.
    # "assigned" fields are set independently (not by transactions) so they
    # are intentionally excluded — only "issued" fields are cleared.
    _PERSONNEL_CLEAR_COLS = [
        'rifle_item_issued',              'rifle_item_issued_timestamp',     'rifle_item_issued_by',
        'pistol_item_issued',             'pistol_item_issued_timestamp',    'pistol_item_issued_by',
        'magazine_item_issued',           'magazine_item_issued_quantity',   'magazine_item_issued_timestamp',   'magazine_item_issued_by',
        'pistol_magazine_item_issued',    'pistol_magazine_item_issued_quantity', 'pistol_magazine_item_issued_timestamp', 'pistol_magazine_item_issued_by',
        'rifle_magazine_item_issued',     'rifle_magazine_item_issued_quantity',  'rifle_magazine_item_issued_timestamp',  'rifle_magazine_item_issued_by',
        'ammunition_item_issued',         'ammunition_item_issued_quantity',   'ammunition_item_issued_timestamp',   'ammunition_item_issued_by',
        'pistol_ammunition_item_issued',  'pistol_ammunition_item_issued_quantity', 'pistol_ammunition_item_issued_timestamp', 'pistol_ammunition_item_issued_by',
        'rifle_ammunition_item_issued',   'rifle_ammunition_item_issued_quantity',  'rifle_ammunition_item_issued_timestamp',  'rifle_ammunition_item_issued_by',
        'pistol_holster_issued',          'pistol_holster_issued_quantity',   'pistol_holster_issued_timestamp',   'pistol_holster_issued_by',
        'magazine_pouch_issued',          'magazine_pouch_issued_quantity',   'magazine_pouch_issued_timestamp',   'magazine_pouch_issued_by',
        'rifle_sling_issued',             'rifle_sling_issued_quantity',      'rifle_sling_issued_timestamp',      'rifle_sling_issued_by',
        'bandoleer_issued',               'bandoleer_issued_quantity',        'bandoleer_issued_timestamp',        'bandoleer_issued_by',
    ]

    # Map checkbox key → (label, db_table).
    # We use raw SQL DELETE instead of ORM .delete() to:
    #   a) bypass per-row post_delete signals (signals.py fires _write_audit_log
    #      for every row, which can create hundreds of AuditLog entries and
    #      exhaust the DB connection — causing the ActivityLog middleware write
    #      to silently fail after this view returns).
    #   b) be significantly faster for bulk deletes.
    # One summarising AuditLog entry is written below instead.
    targets = {
        'transaction_logs': ('Transaction Logs',   TransactionLogs._meta.db_table),
        'transactions':     ('Transactions',        Transaction._meta.db_table),
        'snapshots':        ('Analytics Snapshots', AnalyticsSnapshot._meta.db_table),
    }

    deleted_summary = []
    _clear_personnel = False
    try:
        with _db_conn.cursor() as _cur:

            # ── Step 1: Restore consumable pool quantities BEFORE deleting rows ──
            # We aggregate net depletion (Withdrawals minus Returns) per pool from
            # the Transaction table while it still exists, then add it back.
            # This mirrors the exact sign convention in adjust_consumable_quantities().
            if request.POST.get('truncate_transactions'):
                from armguard.apps.inventory.models import Magazine, Ammunition, Accessory
                _txn_tbl = Transaction._meta.db_table
                _mag_tbl = Magazine._meta.db_table
                _amm_tbl = Ammunition._meta.db_table
                _acc_tbl = Accessory._meta.db_table

                # Magazine pools — FK-linked per pool row
                for _fk_col, _qty_col in [
                    ('pistol_magazine_id', 'pistol_magazine_quantity'),
                    ('rifle_magazine_id',  'rifle_magazine_quantity'),
                ]:
                    _cur.execute(  # noqa: S608
                        f'UPDATE "{_mag_tbl}" '
                        f'SET quantity = GREATEST(0, quantity + COALESCE(CAST(('
                        f'  SELECT'
                        f'    COALESCE(SUM(CASE WHEN transaction_type=\'Withdrawal\' THEN {_qty_col} ELSE 0 END), 0)'
                        f'  - COALESCE(SUM(CASE WHEN transaction_type=\'Return\'    THEN {_qty_col} ELSE 0 END), 0)'
                        f'  FROM "{_txn_tbl}"'
                        f'  WHERE {_fk_col} = "{_mag_tbl}".id'
                        f'    AND {_qty_col} IS NOT NULL'
                        f') AS INTEGER), 0))'
                    )

                # Ammunition pools — FK-linked per pool row
                for _fk_col, _qty_col in [
                    ('pistol_ammunition_id', 'pistol_ammunition_quantity'),
                    ('rifle_ammunition_id',  'rifle_ammunition_quantity'),
                ]:
                    _cur.execute(  # noqa: S608
                        f'UPDATE "{_amm_tbl}" '
                        f'SET quantity = GREATEST(0, quantity + COALESCE(CAST(('
                        f'  SELECT'
                        f'    COALESCE(SUM(CASE WHEN transaction_type=\'Withdrawal\' THEN {_qty_col} ELSE 0 END), 0)'
                        f'  - COALESCE(SUM(CASE WHEN transaction_type=\'Return\'    THEN {_qty_col} ELSE 0 END), 0)'
                        f'  FROM "{_txn_tbl}"'
                        f'  WHERE {_fk_col} = "{_amm_tbl}".id'
                        f'    AND {_qty_col} IS NOT NULL'
                        f') AS INTEGER), 0))'
                    )

                # Accessory pools — no FK; net goes to the highest-quantity pool of
                # each type (mirrors services.py order_by('-quantity').first()).
                for _acc_type, _qty_col in [
                    ('Pistol Holster',        'pistol_holster_quantity'),
                    ('Pistol Magazine Pouch', 'magazine_pouch_quantity'),
                    ('Rifle Sling',           'rifle_sling_quantity'),
                    ('Bandoleer',             'bandoleer_quantity'),
                ]:
                    _cur.execute(  # noqa: S608
                        f'UPDATE "{_acc_tbl}" '
                        f'SET quantity = GREATEST(0, quantity + CAST(('
                        f'  SELECT'
                        f'    COALESCE(SUM(CASE WHEN transaction_type=\'Withdrawal\' THEN {_qty_col} ELSE 0 END), 0)'
                        f'  - COALESCE(SUM(CASE WHEN transaction_type=\'Return\'    THEN {_qty_col} ELSE 0 END), 0)'
                        f'  FROM "{_txn_tbl}"'
                        f'  WHERE {_qty_col} IS NOT NULL'
                        f') AS INTEGER)) '
                        f'WHERE id = ('
                        f'  SELECT id FROM "{_acc_tbl}" WHERE type = %s ORDER BY quantity DESC LIMIT 1'
                        f')',
                        [_acc_type],
                    )

                deleted_summary.append('Inventory pool quantities restored (net of all withdrawals minus returns)')

            # ── Step 2: Delete selected tables ───────────────────────────────────
            for key, (label, table) in targets.items():
                if request.POST.get(f'truncate_{key}'):
                    _cur.execute(f'DELETE FROM "{table}"')  # noqa: S608 — table name from trusted model meta
                    deleted_summary.append(f'{label}: {_cur.rowcount} row(s) deleted')
                    if key in ('transaction_logs', 'transactions'):
                        _clear_personnel = True

            # Clear all transaction-derived fields from Personnel rows so they don't
            # show stale issued/assigned data after the transaction history is wiped.
            if _clear_personnel:
                _p_table = Personnel._meta.db_table
                _set_clause = ', '.join(f'"{col}" = NULL' for col in _PERSONNEL_CLEAR_COLS)
                _cur.execute(f'UPDATE "{_p_table}" SET {_set_clause}')  # noqa: S608
                deleted_summary.append(f'Personnel fields cleared: {_cur.rowcount} record(s) reset')

                # Reset Rifle and Pistol item_status back to 'Available' and clear
                # issued tracking (item_issued_to_id, item_issued_timestamp, item_issued_by).
                for _inv_model in (Rifle, Pistol):
                    _inv_table = _inv_model._meta.db_table
                    _cur.execute(
                        f'UPDATE "{_inv_table}" SET '  # noqa: S608
                        f'"item_status" = \'Available\', '
                        f'"item_issued_to_id" = NULL, '
                        f'"item_issued_timestamp" = NULL, '
                        f'"item_issued_by" = NULL '
                        f'WHERE "item_status" = \'Issued\''
                    )
                    _label = _inv_model.__name__
                    deleted_summary.append(f'{_label} items reset to Available: {_cur.rowcount} item(s)')

        if deleted_summary:
            detail = ' | '.join(deleted_summary)
            AuditLog.objects.create(
                user=request.user,
                action='DELETE',
                model_name='DataTruncation',
                object_pk='—',
                message=f'Manual data truncation by {request.user.username}: {detail}',
                ip_address=_get_client_ip(request),
                user_agent=_get_user_agent(request),
            )
            # Write directly to ActivityLog as a guaranteed failsafe — the
            # middleware normally handles this, but the raw-SQL bulk delete above
            # can leave the DB connection in an unexpected state, causing the
            # middleware's _safe_record() to silently drop the entry.
            from armguard.apps.users.models import ActivityLog
            ActivityLog.objects.create(
                user=request.user,
                ip_address=_get_client_ip(request),
                user_agent=_get_user_agent(request),
                method='POST',
                path=request.path_info,
                view_name='settings-truncate',
                flag='NORMAL',
                status_code=302,
                response_ms=0,
            )
            messages.success(request, f'Truncation complete. {detail}.')
        else:
            messages.warning(request, 'No tables were selected.')
    except Exception as _exc:
        _logger.error('Data truncation failed: %s', _exc, exc_info=True)
        messages.error(
            request,
            f'Truncation failed ({type(_exc).__name__}). No data was changed. '
            f'Check server logs for details.',
        )

    return redirect('system-settings')
