"""
Seed sample data for manually testing Withdrawal / Return flows.

    python manage.py seed_test_data            # create (safe to re-run)
    python manage.py seed_test_data --reset    # delete the sample data first

Creates:
  * 3 personnel (TEST-PERS-001..003)
  * 3 Glock 17 pistols + 3 rifles (2x M14, 1x M4)
  * Magazine pools: Glock 17, M14, 5.56mm 30-rds
  * Ammunition lots: M882 9mm, M80 7.62mm, M855 5.56mm
  * Accessory pools: holster, magazine pouch, rifle sling, bandoleer
All sample serials start with "TEST-" so they are easy to find and remove.
DO NOT run against the production database.
"""
from django.core.management.base import BaseCommand
from django.db import transaction

from armguard.apps.inventory.models import Pistol, Rifle, Magazine, Ammunition, Accessory
from armguard.apps.personnel.models import Personnel

PERSONNEL = [
    dict(Personnel_ID='TEST-PERS-001', AFSN='9000001', rank='AM', first_name='Juan',  last_name='Dela Cruz', middle_initial='S'),
    dict(Personnel_ID='TEST-PERS-002', AFSN='9000002', rank='AM', first_name='Maria', last_name='Santos',    middle_initial='R'),
    dict(Personnel_ID='TEST-PERS-003', AFSN='9000003', rank='AM', first_name='Jose',  last_name='Reyes',     middle_initial='L'),
]
PISTOLS = [('Glock 17 9mm', 'TEST-G17-001', '9001'),
           ('Glock 17 9mm', 'TEST-G17-002', '9002'),
           ('Glock 17 9mm', 'TEST-G17-003', '9003')]
RIFLES = [('M14 Rifle 7.62mm', 'TEST-M14-001', '9001'),
          ('M14 Rifle 7.62mm', 'TEST-M14-002', '9002'),
          ('M16A1 Rifle 5.56mm', 'TEST-M16-001', '9001')]
MAGAZINES = [('Mag Assy, 9mm: Glock 17', 100),
             ('Mag Assy, 7.62mm: M14', 100),
             ('Mag Assy, 5.56mm: 30 rds Cap Alloy', 100)]
AMMO = [('M882 9x19mm Ball 435 Ctg', 'TEST-LOT-M882', 5000),
        ('M80 7.62x51mm Ball 431 Ctg', 'TEST-LOT-M80', 5000),
        ('M855 5.56mm Ball 429 Ctg', 'TEST-LOT-M855', 5000)]
ACCESSORIES = [('Pistol Holster', 50), ('Pistol Magazine Pouch', 50),
               ('Rifle Sling', 50), ('Bandoleer', 50)]


class Command(BaseCommand):
    help = 'Create sample personnel, firearms, magazines, ammo and accessories for testing.'

    def add_arguments(self, parser):
        parser.add_argument('--reset', action='store_true',
                            help='Delete existing TEST- sample data before seeding.')

    def _try(self, label, fn):
        try:
            obj, created = fn()
            self.stdout.write(f"  {'created' if created else 'exists '}  {label}")
        except Exception as exc:  # keep going so one bad row doesn't stop the rest
            self.stdout.write(self.style.WARNING(f"  FAILED   {label}: {exc}"))

    def handle(self, *args, **opts):
        if opts['reset']:
            self.stdout.write('Removing old sample data...')
            Pistol.objects.filter(serial_number__startswith='TEST-').delete()
            Rifle.objects.filter(serial_number__startswith='TEST-').delete()
            Ammunition.objects.filter(lot_number__startswith='TEST-').delete()
            Personnel.objects.filter(AFSN__in=[p['AFSN'] for p in PERSONNEL]).delete()

        with transaction.atomic():
            self.stdout.write('Personnel:')
            for p in PERSONNEL:
                def mk(p=p):
                    found = Personnel.objects.filter(AFSN=p['AFSN']).first()
                    if found:
                        return found, False
                    return Personnel.objects.create(group='A', squadron='1SG', status='Active', **p), True
                self._try(f"{p['rank']} {p['first_name']} {p['last_name']}", mk)

            self.stdout.write('Pistols:')
            for model, sn, num in PISTOLS:
                def mk(model=model, sn=sn, num=num):
                    found = Pistol.objects.filter(serial_number=sn).first()
                    if found:
                        return found, False
                    o = Pistol(model=model, serial_number=sn, item_number=num,
                               item_status='Available', item_condition='Serviceable')
                    o.save()
                    return o, True
                self._try(f'{model} {sn}', mk)

            self.stdout.write('Rifles:')
            for model, sn, num in RIFLES:
                def mk(model=model, sn=sn, num=num):
                    found = Rifle.objects.filter(serial_number=sn).first()
                    if found:
                        return found, False
                    o = Rifle(model=model, serial_number=sn, item_number=num,
                              item_status='Available', item_condition='Serviceable')
                    o.save()
                    return o, True
                self._try(f'{model} {sn}', mk)

            self.stdout.write('Magazine pools:')
            for t, q in MAGAZINES:
                self._try(f'{t} x{q}', lambda t=t, q=q: Magazine.objects.get_or_create(type=t, defaults={'quantity': q}))

            self.stdout.write('Ammunition lots:')
            for t, lot, q in AMMO:
                self._try(f'{t} ({lot}) x{q}', lambda t=t, lot=lot, q=q:
                          Ammunition.objects.get_or_create(lot_number=lot, defaults={'type': t, 'quantity': q}))

            self.stdout.write('Accessory pools:')
            for t, q in ACCESSORIES:
                self._try(f'{t} x{q}', lambda t=t, q=q: Accessory.objects.get_or_create(type=t, defaults={'quantity': q}))

        self.stdout.write(self.style.SUCCESS(
            '\nDone. Suggested test: withdraw TEST-G17-001 + TEST-M14-001 for Juan Dela Cruz, '
            'then try a full return and a pistol-only return.'))
