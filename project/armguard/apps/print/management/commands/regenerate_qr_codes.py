"""
Management command: regenerate_qr_codes
=======================================
Rebuild every QR code image (pistols, rifles, personnel) with the current generator, then
rebuild the item tags and personnel ID cards that embed them.

    python manage.py regenerate_qr_codes            # everything
    python manage.py regenerate_qr_codes --only items
    python manage.py regenerate_qr_codes --only personnel
"""
import os

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = 'Regenerate all QR code images, item tags and personnel ID cards.'

    def add_arguments(self, parser):
        parser.add_argument('--only', choices=['items', 'personnel'], default=None)

    def _write_qr(self, obj, data, folder):
        from utils.qr_generator import generate_qr_code_to_buffer
        rel = f'{folder}/{data}.png'
        full = os.path.join(settings.MEDIA_ROOT, rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, 'wb') as f:
            f.write(generate_qr_code_to_buffer(data).read())
        # targeted UPDATE: no save() side effects (timestamps, audit, regeneration loops)
        type(obj).objects.filter(pk=obj.pk).update(qr_code_image=rel)
        obj.qr_code_image.name = rel

    def handle(self, *args, **opts):
        only = opts['only']
        ok = fail = 0
        if only in (None, 'items'):
            from armguard.apps.inventory.models import Pistol, Rifle
            from utils.item_tag_generator import generate_item_tag
            for model, folder in ((Pistol, 'qr_code_images_pistol'), (Rifle, 'qr_code_images_rifle')):
                for item in model.objects.all():
                    try:
                        self._write_qr(item, item.qr_code or item.item_id, folder)
                        generate_item_tag(item)
                        ok += 1
                        self.stdout.write(self.style.SUCCESS(f'OK    {item.item_id}'))
                    except Exception as exc:
                        fail += 1
                        self.stdout.write(self.style.ERROR(f'FAIL  {item.item_id}: {type(exc).__name__}: {exc}'))
        if only in (None, 'personnel'):
            from armguard.apps.personnel.models import Personnel
            try:
                from utils.personnel_id_card_generator import generate_personnel_id_card
            except Exception:
                generate_personnel_id_card = None
            for p in Personnel.objects.all():
                try:
                    self._write_qr(p, p.qr_code or p.Personnel_ID, 'qr_code_images_personnel')
                    if generate_personnel_id_card:
                        generate_personnel_id_card(p)
                    ok += 1
                    self.stdout.write(self.style.SUCCESS(f'OK    {p.Personnel_ID}'))
                except Exception as exc:
                    fail += 1
                    self.stdout.write(self.style.ERROR(f'FAIL  {p.Personnel_ID}: {type(exc).__name__}: {exc}'))
        self.stdout.write(f'\nDone: {ok} regenerated, {fail} failed.')
