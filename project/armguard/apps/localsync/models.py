"""
Local App sync — server side.

A *LocalClient* is one installation of the ARMGUARD Local App (one PC or a group of
PCs that share an API key). Every request from the Local App must carry:

  * a valid API key            (only its SHA-256 is stored here — never the key)
  * an approved app hash       (SHA-256 of the Local App program file — detects tampering)
  * a registered MAC address   (the PC must be on the client's MAC allow-list)
  * a fresh timestamp + nonce and an HMAC-SHA256 signature over the request
    (blocks replayed or modified requests)

Transactions recorded offline are pushed to /api/local/v1/sync/ and stored as
SyncedTransaction rows so a re-sent batch is never applied twice.
"""
import hashlib
import hmac
import re
import secrets

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

API_KEY_PREFIX = 'agl_'


def normalize_mac(value):
    """Return MAC as 'AA:BB:CC:DD:EE:FF' or raise ValidationError."""
    digits = re.sub(r'[^0-9A-Fa-f]', '', value or '').upper()
    if len(digits) != 12:
        raise ValidationError(f"'{value}' is not a valid MAC address (expected 12 hex digits).")
    return ':'.join(digits[i:i + 2] for i in range(0, 12, 2))


def hash_api_key(key):
    return hashlib.sha256((key or '').encode('utf-8')).hexdigest()


class LocalClient(models.Model):
    name = models.CharField(
        max_length=100, unique=True,
        help_text="Name of this Local App installation, e.g. 'Armory PC 1'.")
    is_active = models.BooleanField(
        default=True, help_text="Untick to immediately block this Local App.")
    api_key_prefix = models.CharField(max_length=16, blank=True, editable=False, db_index=True)
    api_key_hash = models.CharField(max_length=64, blank=True, editable=False)
    key_rotated_at = models.DateTimeField(null=True, blank=True, editable=False)
    allowed_app_hashes = models.TextField(
        blank=True,
        help_text="SHA-256 app hash(es) of approved Local App builds, one per line. "
                  "The Local App shows its hash on its Settings tab. A modified program "
                  "produces a different hash and is refused.")
    enforce_mac = models.BooleanField(
        default=True,
        help_text="Only accept requests from PCs whose MAC address is listed below.")
    service_user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True,
        related_name='local_clients',
        help_text="Server account that synced transactions are recorded under "
                  "(must be allowed to create transactions).")
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_seen_at = models.DateTimeField(null=True, blank=True, editable=False)
    last_seen_ip = models.GenericIPAddressField(null=True, blank=True, editable=False)
    last_seen_mac = models.CharField(max_length=17, blank=True, editable=False)

    class Meta:
        verbose_name = 'Local App client'
        verbose_name_plural = 'Local App clients'
        ordering = ['name']

    def __str__(self):
        return self.name

    # -- API key ---------------------------------------------------------------
    def issue_api_key(self):
        """Generate a new key, store only its hash, and return the plain key ONCE."""
        key = API_KEY_PREFIX + secrets.token_urlsafe(32)
        self.api_key_prefix = key[:12]
        self.api_key_hash = hash_api_key(key)
        self.key_rotated_at = timezone.now()
        return key

    def check_api_key(self, key):
        return bool(self.api_key_hash) and hmac.compare_digest(self.api_key_hash, hash_api_key(key))

    # -- App hash / MAC ----------------------------------------------------------
    def approved_app_hashes(self):
        return {h.strip().lower() for h in (self.allowed_app_hashes or '').split() if h.strip()}

    def mac_is_allowed(self, mac):
        if not self.enforce_mac:
            return True
        return self.macs.filter(mac_address=mac, is_active=True).exists()


class LocalClientMAC(models.Model):
    client = models.ForeignKey(LocalClient, on_delete=models.CASCADE, related_name='macs')
    mac_address = models.CharField(
        max_length=17, help_text="Format AA:BB:CC:DD:EE:FF (dashes are accepted too).")
    label = models.CharField(max_length=100, blank=True, help_text="e.g. 'Armory desk PC'")
    is_active = models.BooleanField(default=True)
    added_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Allowed MAC address'
        verbose_name_plural = 'Allowed MAC addresses'
        unique_together = (('client', 'mac_address'),)

    def __str__(self):
        return f'{self.mac_address} ({self.label or self.client})'

    def clean(self):
        self.mac_address = normalize_mac(self.mac_address)

    def save(self, *args, **kwargs):
        self.mac_address = normalize_mac(self.mac_address)
        super().save(*args, **kwargs)


class SyncedTransaction(models.Model):
    STATUS_CHOICES = [('accepted', 'Accepted'), ('rejected', 'Rejected')]

    client = models.ForeignKey(LocalClient, on_delete=models.SET_NULL, null=True, related_name='synced')
    client_uuid = models.UUIDField(unique=True, help_text="ID the Local App gave this transaction.")
    operator = models.CharField(max_length=100, blank=True)
    transaction_type = models.CharField(max_length=20, blank=True)
    created_at_local = models.DateTimeField(null=True, blank=True,
                                            help_text="When it was recorded on the Local App.")
    payload = models.JSONField(default=dict)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES)
    transaction = models.ForeignKey('transactions.Transaction', on_delete=models.SET_NULL,
                                    null=True, blank=True, related_name='+')
    error = models.TextField(blank=True)
    received_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Synced transaction'
        verbose_name_plural = 'Synced transactions'
        ordering = ['-received_at']

    def __str__(self):
        return f'{self.transaction_type} from {self.client} — {self.status}'


class LocalAccessLog(models.Model):
    client = models.ForeignKey(LocalClient, on_delete=models.SET_NULL, null=True, blank=True,
                               related_name='access_logs')
    at = models.DateTimeField(auto_now_add=True, db_index=True)
    ip = models.GenericIPAddressField(null=True, blank=True)
    mac = models.CharField(max_length=40, blank=True)
    path = models.CharField(max_length=200, blank=True)
    success = models.BooleanField(default=False)
    reason = models.CharField(max_length=255, blank=True)

    class Meta:
        verbose_name = 'Local App access log'
        verbose_name_plural = 'Local App access logs'
        ordering = ['-at']

    def __str__(self):
        return f"{'OK' if self.success else 'DENIED'} {self.path} {self.at:%Y-%m-%d %H:%M}"
