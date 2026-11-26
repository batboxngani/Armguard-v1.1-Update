"""Replace the local working copy with the server's data (mirror)."""
import logging

from django.apps import apps
from django.core import serializers
from django.db import connection, transaction

from . import signals as _sig

logger = logging.getLogger('armguard.offline')


def apply_snapshot(snap):
    order = snap.get('order') or []
    data = snap.get('models') or {}
    _sig._SYNC_APPLYING['on'] = True
    try:
        with transaction.atomic():
            with connection.cursor() as c:
                c.execute('PRAGMA defer_foreign_keys = ON')
            # delete children first, then parents
            for label in reversed(order):
                model = apps.get_model(label)
                with connection.cursor() as c:
                    for f in model._meta.local_many_to_many:
                        c.execute(f'DELETE FROM "{f.remote_field.through._meta.db_table}"')
                    c.execute(f'DELETE FROM "{model._meta.db_table}"')
            for label in order:
                objs = list(serializers.deserialize('json', data.get(label, '[]'), ignorenonexistent=True))
                model = apps.get_model(label)
                plain = [o.object for o in objs]
                if plain:
                    model._base_manager.bulk_create(plain, batch_size=500)
                # many-to-many rows written directly (no m2m_changed signals, which would
                # re-apply role defaults). Permission links are skipped: permission IDs differ
                # per database and ARMGUARD's roles live on UserProfile.
                for o in objs:
                    for name, values in (o.m2m_data or {}).items():
                        if name in ('user_permissions', 'permissions') or not values:
                            continue
                        f = model._meta.get_field(name)
                        through = f.remote_field.through
                        src = f.m2m_field_name()
                        dst = f.m2m_reverse_field_name()
                        through.objects.bulk_create(
                            [through(**{f'{src}_id': o.object.pk, f'{dst}_id': v}) for v in values],
                            ignore_conflicts=True)
            # keep auto-increment ahead of the server's IDs so local IDs never collide
            with connection.cursor() as c:
                for label in order:
                    m = apps.get_model(label)
                    if m._meta.pk.get_internal_type() in ('AutoField', 'BigAutoField'):
                        mx = m._base_manager.order_by('-pk').values_list('pk', flat=True).first() or 0
                        c.execute('DELETE FROM sqlite_sequence WHERE name=%s', [m._meta.db_table])
                        c.execute('INSERT INTO sqlite_sequence(name, seq) VALUES (%s, %s)',
                                  [m._meta.db_table, mx + 100000])
    finally:
        _sig._SYNC_APPLYING['on'] = False
    from django.core.cache import cache
    cache.clear()       # dashboard numbers, SystemSettings, purposes
    logger.info('Local mirror refreshed (%s)', snap.get('version', '')[:12])


def prefetch_media():
    """Download missing item tags / QR codes / ID cards so they also show offline."""
    import os
    from urllib.parse import quote
    from django.conf import settings
    from . import sync
    wanted = []
    for label, fields in (('inventory.Pistol', ('item_tag', 'qr_code_image')),
                          ('inventory.Rifle', ('item_tag', 'qr_code_image')),
                          ('personnel.Personnel', ('qr_code_image',))):
        try:
            model = apps.get_model(label)
        except LookupError:
            continue
        names = [f for f in fields if f in {x.name for x in model._meta.get_fields()}]
        for row in model.objects.values_list(*names):
            wanted += [r for r in row if r]
    try:
        for p in model.objects.values_list('Personnel_ID', flat=True):
            wanted += [f'personnel_id_cards/{p}_front.png', f'personnel_id_cards/{p}_back.png']
    except Exception:
        pass
    got = 0
    for rel in wanted:
        full = os.path.join(str(settings.MEDIA_ROOT), rel)
        if os.path.isfile(full):
            continue
        try:
            data = sync.request('GET', 'media/?path=' + quote(rel), timeout=20, raw=True)
        except Exception:
            continue
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, 'wb') as f:
            f.write(data)
        got += 1
    if got:
        logger.info('Downloaded %s media files for offline use', got)
