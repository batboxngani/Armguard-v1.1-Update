import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ('transactions', '0012_transactionlogs_discrepancy_items'),
    ]

    operations = [
        migrations.CreateModel(
            name='LocalClient',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(help_text="Name of this Local App installation, e.g. 'Armory PC 1'.", max_length=100, unique=True)),
                ('is_active', models.BooleanField(default=True, help_text='Untick to immediately block this Local App.')),
                ('api_key_prefix', models.CharField(blank=True, db_index=True, editable=False, max_length=16)),
                ('api_key_hash', models.CharField(blank=True, editable=False, max_length=64)),
                ('key_rotated_at', models.DateTimeField(blank=True, editable=False, null=True)),
                ('allowed_app_hashes', models.TextField(blank=True, help_text='SHA-256 app hash(es) of approved Local App builds, one per line. The Local App shows its hash on its Settings tab. A modified program produces a different hash and is refused.')),
                ('enforce_mac', models.BooleanField(default=True, help_text='Only accept requests from PCs whose MAC address is listed below.')),
                ('notes', models.TextField(blank=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('last_seen_at', models.DateTimeField(blank=True, editable=False, null=True)),
                ('last_seen_ip', models.GenericIPAddressField(blank=True, editable=False, null=True)),
                ('last_seen_mac', models.CharField(blank=True, editable=False, max_length=17)),
                ('service_user', models.ForeignKey(blank=True, help_text='Server account that synced transactions are recorded under (must be allowed to create transactions).', null=True, on_delete=django.db.models.deletion.PROTECT, related_name='local_clients', to=settings.AUTH_USER_MODEL)),
            ],
            options={'verbose_name': 'Local App client', 'verbose_name_plural': 'Local App clients', 'ordering': ['name']},
        ),
        migrations.CreateModel(
            name='LocalClientMAC',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('mac_address', models.CharField(help_text='Format AA:BB:CC:DD:EE:FF (dashes are accepted too).', max_length=17)),
                ('label', models.CharField(blank=True, help_text="e.g. 'Armory desk PC'", max_length=100)),
                ('is_active', models.BooleanField(default=True)),
                ('added_at', models.DateTimeField(auto_now_add=True)),
                ('client', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='macs', to='localsync.localclient')),
            ],
            options={'verbose_name': 'Allowed MAC address', 'verbose_name_plural': 'Allowed MAC addresses', 'unique_together': {('client', 'mac_address')}},
        ),
        migrations.CreateModel(
            name='SyncedTransaction',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('client_uuid', models.UUIDField(help_text='ID the Local App gave this transaction.', unique=True)),
                ('operator', models.CharField(blank=True, max_length=100)),
                ('transaction_type', models.CharField(blank=True, max_length=20)),
                ('created_at_local', models.DateTimeField(blank=True, help_text='When it was recorded on the Local App.', null=True)),
                ('payload', models.JSONField(default=dict)),
                ('status', models.CharField(choices=[('accepted', 'Accepted'), ('rejected', 'Rejected')], max_length=10)),
                ('error', models.TextField(blank=True)),
                ('received_at', models.DateTimeField(auto_now_add=True)),
                ('client', models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='synced', to='localsync.localclient')),
                ('transaction', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to='transactions.transaction')),
            ],
            options={'verbose_name': 'Synced transaction', 'verbose_name_plural': 'Synced transactions', 'ordering': ['-received_at']},
        ),
        migrations.CreateModel(
            name='LocalAccessLog',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('at', models.DateTimeField(auto_now_add=True, db_index=True)),
                ('ip', models.GenericIPAddressField(blank=True, null=True)),
                ('mac', models.CharField(blank=True, max_length=40)),
                ('path', models.CharField(blank=True, max_length=200)),
                ('success', models.BooleanField(default=False)),
                ('reason', models.CharField(blank=True, max_length=255)),
                ('client', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='access_logs', to='localsync.localclient')),
            ],
            options={'verbose_name': 'Local App access log', 'verbose_name_plural': 'Local App access logs', 'ordering': ['-at']},
        ),
    ]
