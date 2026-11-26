from django.db import migrations, models


class Migration(migrations.Migration):
    initial = True
    dependencies = []
    operations = [
        migrations.CreateModel(
            name='SyncConfig',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('server_url', models.CharField(blank=True, max_length=300)),
                ('api_key_enc', models.TextField(blank=True)),
                ('ca_file', models.CharField(blank=True, max_length=500)),
                ('mirror_version', models.CharField(blank=True, max_length=64)),
                ('mirrored_at', models.DateTimeField(blank=True, null=True)),
                ('last_ok_at', models.DateTimeField(blank=True, null=True)),
                ('last_error', models.TextField(blank=True)),
                ('online', models.BooleanField(default=False)),
            ],
        ),
        migrations.CreateModel(
            name='PendingTransaction',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('client_uuid', models.UUIDField(unique=True)),
                ('local_transaction_id', models.IntegerField(blank=True, null=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('operator', models.CharField(blank=True, max_length=150)),
                ('summary', models.CharField(blank=True, max_length=300)),
                ('payload', models.JSONField(default=dict)),
                ('status', models.CharField(choices=[('pending', 'Pending'), ('accepted', 'Accepted'), ('rejected', 'Rejected')], db_index=True, default='pending', max_length=10)),
                ('server_transaction_id', models.IntegerField(blank=True, null=True)),
                ('error', models.TextField(blank=True)),
                ('synced_at', models.DateTimeField(blank=True, null=True)),
            ],
            options={'ordering': ['created_at']},
        ),
    ]
