from django.db import migrations

SQUADRONS = [
    '9533RDS', '9531SSS', '9532TS',
    'HAS 953', 'HAS 950', 'HAS 952', 'HAS 951',
    '9511', '9512', '9513', '9514', '9521', '9522',
]


def add_squadrons(apps, schema_editor):
    Sq = apps.get_model('personnel', 'PersonnelSquadron')
    for i, name in enumerate(SQUADRONS):
        obj, created = Sq.objects.get_or_create(name=name, defaults={'order': i})
        if not created and obj.order != i:
            obj.order = i
            obj.save(update_fields=['order'])


def remove_squadrons(apps, schema_editor):
    apps.get_model('personnel', 'PersonnelSquadron').objects.filter(name__in=SQUADRONS).delete()


class Migration(migrations.Migration):
    dependencies = [('personnel', '0009_alter_tel_allow_10_or_11_digits')]
    operations = [migrations.RunPython(add_squadrons, remove_squadrons)]
