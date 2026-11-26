from django.apps import AppConfig


class LocalsyncConfig(AppConfig):
    name = 'armguard.apps.localsync'
    label = 'localsync'
    verbose_name = 'Local App (offline sync)'
    default_auto_field = 'django.db.models.BigAutoField'
