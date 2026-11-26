from django.contrib import admin, messages
from django.utils.html import format_html

from .models import LocalAccessLog, LocalClient, LocalClientMAC, SyncedTransaction


class LocalClientMACInline(admin.TabularInline):
    model = LocalClientMAC
    extra = 1
    fields = ('mac_address', 'label', 'is_active', 'added_at')
    readonly_fields = ('added_at',)


@admin.register(LocalClient)
class LocalClientAdmin(admin.ModelAdmin):
    list_display = ('name', 'is_active', 'key_status', 'mac_count', 'hash_count',
                    'service_user', 'last_seen_at', 'last_seen_mac', 'last_seen_ip')
    list_filter = ('is_active', 'enforce_mac')
    search_fields = ('name', 'macs__mac_address', 'notes')
    inlines = [LocalClientMACInline]
    readonly_fields = ('api_key_prefix', 'key_rotated_at', 'created_at',
                       'last_seen_at', 'last_seen_ip', 'last_seen_mac')
    fieldsets = (
        (None, {'fields': ('name', 'is_active', 'service_user', 'notes')}),
        ('API key', {
            'fields': ('api_key_prefix', 'key_rotated_at'),
            'description': 'A key is generated automatically when the client is created. '
                           'Only its first characters are stored in readable form — the full key '
                           'is shown once, right after saving. Use the "Generate new API key" '
                           'action to replace a lost or leaked key.',
        }),
        ('App hash', {'fields': ('allowed_app_hashes',)}),
        ('MAC address control', {'fields': ('enforce_mac',)}),
        ('Status', {'fields': ('created_at', 'last_seen_at', 'last_seen_ip', 'last_seen_mac')}),
    )
    actions = ['regenerate_key', 'disable_clients', 'enable_clients']

    @admin.display(description='API key')
    def key_status(self, obj):
        if not obj.api_key_hash:
            return format_html('<span style="color:#dc2626">none</span>')
        return f'{obj.api_key_prefix}…'

    @admin.display(description='MACs')
    def mac_count(self, obj):
        return obj.macs.filter(is_active=True).count()

    @admin.display(description='App hashes')
    def hash_count(self, obj):
        return len(obj.approved_app_hashes())

    def _show_key(self, request, obj, key):
        self.message_user(request, format_html(
            'API key for <b>{}</b> — copy it into the Local App now, it will <b>not</b> be shown again:'
            '<br><code style="font-size:14px;user-select:all">{}</code>', obj.name, key),
            level=messages.WARNING)

    def save_model(self, request, obj, form, change):
        new_key = None
        if not obj.api_key_hash:
            new_key = obj.issue_api_key()
        super().save_model(request, obj, form, change)
        if new_key:
            self._show_key(request, obj, new_key)

    @admin.action(description='Generate new API key (old key stops working)')
    def regenerate_key(self, request, queryset):
        for obj in queryset:
            key = obj.issue_api_key()
            obj.save(update_fields=['api_key_prefix', 'api_key_hash', 'key_rotated_at'])
            self._show_key(request, obj, key)

    @admin.action(description='Disable selected Local App clients')
    def disable_clients(self, request, queryset):
        n = queryset.update(is_active=False)
        self.message_user(request, f'{n} client(s) disabled.')

    @admin.action(description='Enable selected Local App clients')
    def enable_clients(self, request, queryset):
        n = queryset.update(is_active=True)
        self.message_user(request, f'{n} client(s) enabled.')


@admin.register(SyncedTransaction)
class SyncedTransactionAdmin(admin.ModelAdmin):
    list_display = ('received_at', 'client', 'transaction_type', 'operator', 'status',
                    'transaction', 'created_at_local', 'short_error')
    list_filter = ('status', 'client', 'transaction_type')
    search_fields = ('client_uuid', 'operator', 'error')
    readonly_fields = [f.name for f in SyncedTransaction._meta.fields]

    @admin.display(description='Error')
    def short_error(self, obj):
        return (obj.error or '')[:80]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(LocalAccessLog)
class LocalAccessLogAdmin(admin.ModelAdmin):
    list_display = ('at', 'client', 'success', 'mac', 'ip', 'path', 'reason')
    list_filter = ('success', 'client')
    search_fields = ('mac', 'ip', 'reason')
    readonly_fields = [f.name for f in LocalAccessLog._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
