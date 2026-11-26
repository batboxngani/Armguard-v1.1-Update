"""
Local App API endpoints  (all under /api/local/v1/, all signed — see auth.py)

GET  ping/       connection + auth check, returns server time
GET  lookups/    personnel, pistols, rifles, magazines, ammo, purposes, open-items
                 (cached by the Local App so it can work offline)
POST sync/       push a batch of transactions recorded on the Local App
"""
import base64
import json
import logging
import uuid

from django.db import transaction as db_tx
from django.http import JsonResponse
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .auth import local_api
from .models import SyncedTransaction

logger = logging.getLogger('armguard.localsync')

MAX_BATCH = 200


@local_api(methods=('GET',))
def ping(request):
    return JsonResponse({
        'ok': True,
        'client': request.local_client.name,
        'server_time': timezone.now().isoformat(),
    })


@local_api(methods=('GET',), log_success=True)
def lookups(request):
    """Everything the Local App needs to work like the web app while offline."""
    from armguard.apps.inventory.models import (Pistol, Rifle, Magazine, Ammunition, Accessory,
                                                 MAG_WEAPON_COMPATIBILITY, AMMO_WEAPON_COMPATIBILITY)
    from armguard.apps.personnel.models import Personnel
    from armguard.apps.transactions.models import TransactionPurpose, Transaction, TransactionLogs
    from armguard.apps.users.models import SystemSettings

    def person_label(p):
        mi = f' {p.middle_initial}' if (p.middle_initial or '').strip() else ''
        return f'{p.rank} {p.first_name}{mi} {p.last_name} {p.AFSN}'

    def arm(x):
        return {'id': x.item_id, 'label': f'{x.model} ({x.serial_number})', 'status': x.item_status,
                'condition': x.item_condition, 'issued_to': x.item_issued_to_id, 'model': x.model,
                'serial': x.serial_number, 'item_number': getattr(x, 'item_number', '')}

    # Open items per personnel (what a Return must bring back), from open withdrawal logs.
    open_items = {}
    for lg in TransactionLogs.objects.filter(log_status__in=['Open', 'Partially Returned']):
        d = open_items.setdefault(lg.personnel_id_id, {})
        if lg.withdraw_pistol_id and not lg.return_pistol_id:
            d['pistol'] = lg.withdraw_pistol_id
        if lg.withdraw_rifle_id and not lg.return_rifle_id:
            d['rifle'] = lg.withdraw_rifle_id
        for k in ('pistol_magazine', 'rifle_magazine', 'pistol_ammunition', 'rifle_ammunition'):
            if getattr(lg, f'withdraw_{k}_id') and not getattr(lg, f'return_{k}_id'):
                d[k] = getattr(lg, f'withdraw_{k}_id')
                d[f'{k}_quantity'] = getattr(lg, f'withdraw_{k}_quantity')
        for k in ('pistol_holster', 'magazine_pouch', 'rifle_sling', 'bandoleer'):
            if getattr(lg, f'withdraw_{k}_quantity') and not getattr(lg, f'return_{k}_quantity'):
                d[k] = getattr(lg, f'withdraw_{k}_quantity')
        if lg.issuance_type:
            d['issuance_type'] = lg.issuance_type

    try:
        s = SystemSettings.get()
        sys_cfg = {'tr_default_return_hours': s.tr_default_return_hours or 24,
                   'default_issuance_type': s.default_issuance_type or 'TR (Temporary Receipt)'}
    except Exception:
        sys_cfg = {'tr_default_return_hours': 24, 'default_issuance_type': 'TR (Temporary Receipt)'}

    try:
        from armguard.apps.dashboard.views import _card_stats
        cards = _card_stats()
    except Exception:
        cards = {}

    recent = []
    for t in (Transaction.objects.select_related('personnel', 'pistol', 'rifle')
              .order_by('-timestamp')[:50]):
        recent.append({
            'id': t.transaction_id, 'type': t.transaction_type, 'timestamp': t.timestamp.isoformat(),
            'personnel': person_label(t.personnel) if t.personnel else '',
            'pistol': t.pistol.item_id if t.pistol else None, 'rifle': t.rifle.item_id if t.rifle else None,
            'issuance_type': t.issuance_type or '', 'purpose': t.purpose_other or t.purpose or '',
            'by': t.transaction_personnel or '',
        })

    data = {
        'server_time': timezone.now().isoformat(),
        'personnel': [
            {'id': p.Personnel_ID, 'label': person_label(p), 'status': p.status, 'rank': p.rank,
             'name': f'{p.first_name} {p.last_name}', 'afsn': p.AFSN,
             'pistol_issued': p.pistol_item_issued or None,
             'rifle_issued': p.rifle_item_issued or None,
             'open': open_items.get(p.Personnel_ID, {})}
            for p in Personnel.objects.all().order_by('last_name', 'first_name')
        ],
        'pistols': [arm(x) for x in Pistol.objects.all().order_by('model', 'serial_number')],
        'rifles': [arm(x) for x in Rifle.objects.all().order_by('model', 'serial_number')],
        'magazines': [
            {'id': m.pk, 'label': str(m), 'type': m.type, 'weapon_type': m.weapon_type,
             'capacity': m.capacity, 'quantity': m.quantity}
            for m in Magazine.objects.all().order_by('weapon_type', 'type')
        ],
        'ammunition': [
            {'id': a.pk, 'label': f'{a.type} — lot {a.lot_number}', 'type': a.type, 'quantity': a.quantity}
            for a in Ammunition.objects.all().order_by('type')
        ],
        'accessories': [{'type': a.type, 'quantity': a.quantity} for a in Accessory.objects.all()],
        'purposes': [
            {'name': t.name, 'is_others': bool(getattr(t, 'is_others_type', False))}
            for t in TransactionPurpose.get_active()
        ],
        'purpose_config': TransactionPurpose.get_config_dict(),
        'mag_compat': MAG_WEAPON_COMPATIBILITY,
        'ammo_compat': AMMO_WEAPON_COMPATIBILITY,
        'settings': sys_cfg,
        'dashboard': {k: v for k, v in cards.items() if isinstance(v, (int, float, str))},
        'recent_transactions': recent,
    }
    return JsonResponse(data)


def _apply_one(item, client):
    """Validate + save one offline transaction through the normal web-form rules."""
    from armguard.apps.transactions.forms import WithdrawalReturnTransactionForm

    user = client.service_user
    if user is None:
        return None, 'No service user is set for this Local App client (Django Admin).'

    fields = dict(item.get('fields') or {})
    if fields.get('transaction_type') == 'Return':
        # Return everything that went out with each returned firearm. The form only
        # fills an accessory in when the open withdrawal record actually has it.
        if fields.get('pistol'):
            fields['include_pistol_holster'] = True
            fields['include_magazine_pouch'] = True
        if fields.get('rifle'):
            fields['include_rifle_sling'] = True
            fields['include_bandoleer'] = True
    for k in ('include_pistol_holster', 'include_magazine_pouch', 'include_rifle_sling', 'include_bandoleer'):
        if fields.get(k) in (True, 'true', 'on', '1', 1):
            fields[k] = 'on'
        else:
            fields.pop(k, None)
    data = {k: ('' if v is None else str(v)) for k, v in fields.items()}
    for k in item.get('discrepancy_items') or []:
        data[f'disc_{k}'] = 'on'

    files = {}
    pf = (item.get('files') or {}).get('par_document')
    if pf and pf.get('b64'):
        from django.core.files.uploadedfile import SimpleUploadedFile
        files['par_document'] = SimpleUploadedFile(pf.get('name') or 'par.pdf', base64.b64decode(pf['b64']),
                                                   'application/pdf')
    form = WithdrawalReturnTransactionForm(data=data, files=files or None)
    if not form.is_valid():
        msgs = []
        for fld, errs in form.errors.items():
            for e in errs:
                msgs.append(e if fld == '__all__' else f'{fld}: {e}')
        return None, ' | '.join(msgs) or 'Validation failed.'

    txn = form.save(commit=False)
    operator = (item.get('operator') or '').strip()
    txn.transaction_personnel = (f'{operator} (Local App: {client.name})' if operator
                                 else f'Local App: {client.name}')[:100]
    if item.get('notes_suffix'):
        txn.notes = ((txn.notes or '') + '\n' + item['notes_suffix']).strip()
    txn._discrepancy_items = getattr(form.instance, '_discrepancy_items', set())
    txn.save(user=user)
    _create_discrepancies(item, txn, user)
    return txn, None


def _create_discrepancies(item, txn, user):
    """Re-create the discrepancy reports the operator filed on the Local App."""
    items = item.get('discrepancies') or []
    if not items:
        return
    from django.core.files.uploadedfile import SimpleUploadedFile
    from armguard.apps.inventory.models import Pistol, Rifle
    from armguard.apps.inventory.pistol_rifle_discrepancy_model import FirearmDiscrepancy, DISCREPANCY_TYPE_CHOICES
    from armguard.apps.transactions.views import _validate_discrepancy_image
    valid = [c for c, _ in DISCREPANCY_TYPE_CHOICES]
    for d in items:
        try:
            dtype = d.get('discrepancy_type') if d.get('discrepancy_type') in valid else ('Missing' if 'Missing' in valid else valid[0])
            imgs = []
            for im in (d.get('images') or [])[:5]:
                try:
                    f = SimpleUploadedFile(im.get('name') or 'image.jpg', base64.b64decode(im.get('b64') or ''),
                                           im.get('content_type') or 'image/jpeg')
                    imgs.append(_validate_discrepancy_image(f))
                except Exception:
                    imgs.append(None)
            imgs += [None] * (5 - len(imgs))
            kw = dict(
                pistol_id=d.get('pistol') if d.get('pistol') and Pistol.objects.filter(pk=d['pistol']).exists() else None,
                rifle_id=d.get('rifle') if d.get('rifle') and Rifle.objects.filter(pk=d['rifle']).exists() else None,
                withdrawer=txn.personnel, related_transaction=txn, discrepancy_type=dtype,
                description=(d.get('description') or 'Reported on the ARMGUARD Local App.'),
                status='Open', reported_by=user,
                image=imgs[0], image_2=imgs[1], image_3=imgs[2], image_4=imgs[3], image_5=imgs[4],
            )
            if d.get('accessory_type'):
                kw['accessory_type'] = d['accessory_type']
            if d.get('accessory_quantity'):
                kw['accessory_quantity'] = d['accessory_quantity']
            FirearmDiscrepancy.objects.create(**kw)
        except Exception:
            logger.exception('Local App: discrepancy re-creation failed for transaction %s', txn.pk)


@local_api(methods=('POST',), log_success=True)
def sync(request):
    client = request.local_client
    try:
        body = json.loads(request._agl_body or b'{}')
    except ValueError:
        return JsonResponse({'error': 'Body must be JSON.'}, status=400)
    items = body.get('transactions') or []
    if not isinstance(items, list) or len(items) > MAX_BATCH:
        return JsonResponse({'error': f'transactions must be a list of at most {MAX_BATCH}.'}, status=400)

    results = []
    # Oldest first so withdrawals are applied before the returns that depend on them.
    items = sorted(items, key=lambda i: i.get('created_at') or '')
    for item in items:
        try:
            cuuid = uuid.UUID(str(item.get('client_uuid')))
        except (ValueError, TypeError):
            results.append({'client_uuid': item.get('client_uuid'), 'status': 'rejected',
                            'error': 'Invalid client_uuid.'})
            continue

        existing = SyncedTransaction.objects.filter(client_uuid=cuuid).first()
        if existing:
            results.append({'client_uuid': str(cuuid), 'status': existing.status,
                            'transaction_id': existing.transaction_id,
                            'error': existing.error, 'duplicate': True})
            continue

        txn, err = None, None
        try:
            with db_tx.atomic():
                txn, err = _apply_one(item, client)
                if err:
                    raise _Rollback()
        except _Rollback:
            pass
        except Exception as exc:  # model-level ValidationError or unexpected error
            msgs = getattr(exc, 'messages', None)
            err = ' | '.join(msgs) if msgs else str(exc)
            logger.exception('Local App sync item failed: %s', cuuid)

        fields = item.get('fields') or {}
        SyncedTransaction.objects.create(
            client=client, client_uuid=cuuid,
            operator=(item.get('operator') or '')[:100],
            transaction_type=(fields.get('transaction_type') or '')[:20],
            created_at_local=parse_datetime(item.get('created_at') or '') if item.get('created_at') else None,
            payload=item, status='rejected' if err else 'accepted',
            transaction=txn if not err else None, error=err or '',
        )
        results.append({'client_uuid': str(cuuid), 'status': 'rejected' if err else 'accepted',
                        'transaction_id': txn.transaction_id if (txn and not err) else None,
                        'error': err or ''})

    if any(r['status'] == 'accepted' and not r.get('duplicate') for r in results):
        try:
            from armguard.apps.dashboard.views import invalidate_dashboard_cache
            invalidate_dashboard_cache()
        except Exception:
            pass
    return JsonResponse({'results': results})


class _Rollback(Exception):
    pass


# ── Full mirror for the Local App (runs the whole ARMGUARD app offline) ─────────
_SNAPSHOT_CANDIDATES = [
    'auth.Group', 'auth.User', 'users.UserProfile', 'users.SystemSettings',
    'personnel.PersonnelGroup', 'personnel.PersonnelSquadron', 'personnel.Personnel',
    'inventory.Category', 'inventory.Location', 'inventory.Pistol', 'inventory.Rifle',
    'inventory.Magazine', 'inventory.Ammunition', 'inventory.Accessory',
    'transactions.TransactionPurpose', 'transactions.Transaction', 'transactions.TransactionLogs',
    'inventory.FirearmDiscrepancy',
]



def _snapshot_models():
    """Only models that exist in this ARMGUARD build (e.g. some builds have no Location)."""
    from django.apps import apps
    out = []
    for label in _SNAPSHOT_CANDIDATES:
        try:
            apps.get_model(label)
        except LookupError:
            continue
        out.append(label)
    return out


_FINGERPRINT_PROBES = {
    'inventory.Pistol': ('pk', 'item_status', 'item_condition', 'item_issued_to'),
    'inventory.Rifle': ('pk', 'item_status', 'item_condition', 'item_issued_to'),
    'inventory.Magazine': ('pk', 'quantity'),
    'inventory.Ammunition': ('pk', 'quantity'),
    'inventory.Accessory': ('pk', 'quantity'),
    'personnel.Personnel': ('pk', 'status', 'pistol_item_issued', 'rifle_item_issued'),
    'transactions.Transaction': ('pk',),
    'transactions.TransactionLogs': ('pk', 'log_status'),
    'inventory.FirearmDiscrepancy': ('pk', 'status'),
    'auth.User': ('pk', 'password', 'is_active', 'is_staff', 'is_superuser'),
}


def _fingerprint():
    """Cheap change-detector so the Local App only downloads a new mirror when data changed."""
    import hashlib
    from django.apps import apps
    h = hashlib.sha256()
    present = _snapshot_models()
    for label in present:
        h.update(f'{label}:{apps.get_model(label).objects.count()};'.encode())
    for label, fields in _FINGERPRINT_PROBES.items():
        if label not in present:
            continue
        for row in apps.get_model(label).objects.order_by('pk').values_list(*fields):
            h.update(repr(row).encode())
    for label in ('users.SystemSettings', 'transactions.TransactionPurpose', 'users.UserProfile'):
        if label not in present:
            continue
        for row in apps.get_model(label).objects.order_by('pk').values():
            h.update(repr(sorted(row.items())).encode())
    return h.hexdigest()


@local_api(methods=('GET',))
def version(request):
    return JsonResponse({'version': _fingerprint(), 'server_time': timezone.now().isoformat()})


@local_api(methods=('GET',), log_success=True)
def snapshot(request):
    """Every table the Local App needs, serialized with Django's own serializer."""
    from django.apps import apps
    from django.core import serializers
    models_out = {}
    order = _snapshot_models()
    for label in order:
        qs = apps.get_model(label).objects.all().order_by('pk')
        models_out[label] = serializers.serialize('json', qs)
    return JsonResponse({'version': _fingerprint(), 'server_time': timezone.now().isoformat(),
                         'order': order, 'models': models_out})


MEDIA_DIRS = ('item_id_tags/', 'qr_code_images_pistol/', 'qr_code_images_rifle/', 'qr_code_images_personnel/',
              'personnel_images/', 'personnel_id_cards/', 'serial_images/', 'site/', 'discrepancy_images/',
              'TR_PDF/', 'PAR_PDF/')


@local_api(methods=('GET',))
def media(request):
    """Serve one media file (item tags, QR codes, ID cards, photos) to the Local App."""
    import mimetypes
    import os
    from django.conf import settings
    from django.http import FileResponse
    rel = (request.GET.get('path') or '').replace('\\', '/').lstrip('/')
    if '..' in rel.split('/') or not rel.startswith(MEDIA_DIRS):
        return JsonResponse({'error': 'Not allowed.'}, status=403)
    full = os.path.realpath(os.path.join(settings.MEDIA_ROOT, rel))
    root = os.path.realpath(str(settings.MEDIA_ROOT))
    if not full.startswith(root + os.sep) or not os.path.isfile(full):
        return JsonResponse({'error': 'Not found.'}, status=404)
    return FileResponse(open(full, 'rb'), content_type=mimetypes.guess_type(full)[0] or 'application/octet-stream')
