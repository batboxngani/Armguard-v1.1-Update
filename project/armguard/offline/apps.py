from django.apps import AppConfig


class OfflineConfig(AppConfig):
    """ARMGUARD Local (offline node). Only installed by armguard.settings.local."""
    name = 'armguard.offline'
    label = 'offline'
    verbose_name = 'ARMGUARD Local (offline node)'
    default_auto_field = 'django.db.models.BigAutoField'

    def ready(self):
        from . import signals  # noqa: F401  queue every new local transaction
