"""Every transaction saved on this PC is queued for the server.

The local database is a working copy. A Withdrawal/Return saved here (by the normal
ARMGUARD form) is recorded in PendingTransaction; the sync worker sends it to the
server, which applies it with exactly the same rules and becomes the record of truth.
"""
import base64
import logging
import uuid

from django.db import transaction as db_tx
from django.db.models.signals import post_save
from django.dispatch import receiver

from .models import PendingTransaction

logger = logging.getLogger('armguard.offline')

_SYNC_APPLYING = {'on': False}   # set while the mirror is being replaced

FIELDS = ['transaction_type', 'issuance_type', 'purpose', 'purpose_other', 'personnel', 'pistol', 'rifle',
          'pistol_magazine', 'pistol_magazine_quantity', 'rifle_magazine', 'rifle_magazine_quantity',
          'pistol_ammunition', 'pistol_ammunition_quantity', 'rifle_ammunition', 'rifle_ammunition_quantity',
          'pistol_holster_quantity', 'magazine_pouch_quantity', 'rifle_sling_quantity', 'bandoleer_quantity',
          'return_by', 'notes']


def _val(txn, name):
    f = txn._meta.get_field(name)
    v = getattr(txn, f.attname)
    if v is None:
        return None
    if name == 'return_by':
        from django.utils import timezone
        from django.utils.dateparse import parse_datetime
        if isinstance(v, str):                     # not yet converted by the model field
            v = parse_datetime(v) or v
            if isinstance(v, str):
                return v[:16]
        if timezone.is_naive(v):
            v = timezone.make_aware(v)
        return timezone.localtime(v).strftime('%Y-%m-%dT%H:%M')
    return v


def build_payload(txn):
    fields = {k: _val(txn, k) for k in FIELDS}
    fields = {k: v for k, v in fields.items() if v not in (None, '')}
    for k, q in (('include_pistol_holster', 'pistol_holster_quantity'), ('include_magazine_pouch', 'magazine_pouch_quantity'),
                 ('include_rifle_sling', 'rifle_sling_quantity'), ('include_bandoleer', 'bandoleer_quantity')):
        fields[k] = bool(fields.get(q))
    payload = {'fields': fields, 'operator': txn.transaction_personnel or '',
               'discrepancy_items': sorted(getattr(txn, '_discrepancy_items', set()) or [])}
    for k in payload['discrepancy_items']:
        fields[f'disc_{k}'] = 'on'       # server form reads disc_<item> to close the item as a discrepancy
    if txn.par_document and txn.par_document.name:
        try:
            txn.par_document.open('rb')
            payload['files'] = {'par_document': {'name': txn.par_document.name.rsplit('/', 1)[-1],
                                                 'b64': base64.b64encode(txn.par_document.read()).decode()}}
        except Exception:
            logger.exception('Could not attach PAR document for local transaction %s', txn.pk)
        finally:
            try:
                txn.par_document.close()
            except Exception:
                pass
    return payload


@receiver(post_save, sender='transactions.Transaction')
def queue_transaction(sender, instance, created, **kwargs):
    if not created or _SYNC_APPLYING['on'] or kwargs.get('raw'):
        return
    def _add():
        try:
            payload = build_payload(instance)
            arms = ' + '.join(x for x in (instance.pistol_id, instance.rifle_id) if x)
            PendingTransaction.objects.create(
                client_uuid=uuid.uuid4(), local_transaction_id=instance.pk,
                operator=(instance.transaction_personnel or '')[:150],
                summary=f'{instance.transaction_type}: {arms} — {instance.personnel}'[:300],
                payload=payload)
            from .sync import wake
            wake()
        except Exception:
            logger.exception('Failed to queue local transaction %s', instance.pk)
    db_tx.on_commit(_add)


@receiver(post_save, sender='inventory.FirearmDiscrepancy')
def attach_discrepancy(sender, instance, created, **kwargs):
    """Discrepancy reports filed during a local Return travel with that Return."""
    if not created or _SYNC_APPLYING['on'] or kwargs.get('raw') or not instance.related_transaction_id:
        return
    def _add():
        p = PendingTransaction.objects.filter(local_transaction_id=instance.related_transaction_id,
                                              status='pending').first()
        if not p:
            return
        d = {'pistol': instance.pistol_id, 'rifle': instance.rifle_id, 'discrepancy_type': instance.discrepancy_type,
             'description': instance.description, 'accessory_type': getattr(instance, 'accessory_type', '') or '',
             'accessory_quantity': getattr(instance, 'accessory_quantity', None), 'images': []}
        for fld in ('image', 'image_2', 'image_3', 'image_4', 'image_5'):
            f = getattr(instance, fld)
            if f and f.name:
                try:
                    f.open('rb')
                    d['images'].append({'name': f.name.rsplit('/', 1)[-1], 'b64': base64.b64encode(f.read()).decode()})
                    f.close()
                except Exception:
                    pass
        payload = dict(p.payload)
        payload.setdefault('discrepancies', []).append(d)
        p.payload = payload
        p.save(update_fields=['payload'])
    db_tx.on_commit(_add)
