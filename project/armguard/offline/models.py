from django.db import models


class SyncConfig(models.Model):
    """Single row: how this PC connects to the ARMGUARD server."""
    server_url = models.CharField(max_length=300, blank=True)
    api_key_enc = models.TextField(blank=True)
    ca_file = models.CharField(max_length=500, blank=True)
    mirror_version = models.CharField(max_length=64, blank=True)
    mirrored_at = models.DateTimeField(null=True, blank=True)
    last_ok_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True)
    online = models.BooleanField(default=False)

    @classmethod
    def get(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class PendingTransaction(models.Model):
    STATUS = [('pending', 'Pending'), ('accepted', 'Accepted'), ('rejected', 'Rejected')]
    client_uuid = models.UUIDField(unique=True)
    local_transaction_id = models.IntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    operator = models.CharField(max_length=150, blank=True)
    summary = models.CharField(max_length=300, blank=True)
    payload = models.JSONField(default=dict)
    status = models.CharField(max_length=10, choices=STATUS, default='pending', db_index=True)
    server_transaction_id = models.IntegerField(null=True, blank=True)
    error = models.TextField(blank=True)
    synced_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['created_at']
