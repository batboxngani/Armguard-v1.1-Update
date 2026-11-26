"""
Settings for ARMGUARD Local — the full ARMGUARD app running on an armory PC.

* Its own SQLite database in %LOCALAPPDATA%\\ARMGUARD Local (a working copy of the server).
* Records Withdrawals/Returns with the normal ARMGUARD screens, even with no network.
* armguard.offline queues each one and syncs it to the server when it is reachable;
  the server then becomes the record of truth and its data is mirrored back here.
Run with:  python armguard_local_server.py   (or the installed ARMGUARD Local app)
"""
import os
import secrets
from pathlib import Path

DATA_DIR = Path(os.environ.get('ARMGUARD_LOCAL_DATA')
                or Path(os.environ.get('LOCALAPPDATA') or Path.home()) / 'ARMGUARD Local')
DATA_DIR.mkdir(parents=True, exist_ok=True)
_key_file = DATA_DIR / 'secret.key'
if not _key_file.exists():
    _key_file.write_text(secrets.token_urlsafe(50), encoding='utf-8')
os.environ.setdefault('DJANGO_SECRET_KEY', _key_file.read_text(encoding='utf-8').strip())
os.environ.setdefault('ARMGUARD_LOG_DIR', str(DATA_DIR / 'logs'))

from .base import *  # noqa: E402,F401,F403

DEBUG = False
ALLOWED_HOSTS = ['127.0.0.1', 'localhost']
ARMGUARD_OFFLINE_NODE = True
ARMGUARD_API_ENABLED = False

INSTALLED_APPS = [*INSTALLED_APPS, 'armguard.offline']  # noqa: F405
ROOT_URLCONF = 'armguard.offline.root_urls'

# The server owns MFA and single-session enforcement. Here the app is bound to
# 127.0.0.1 and users log in with their (mirrored) server password.
MIDDLEWARE = [m for m in MIDDLEWARE  # noqa: F405
              if m not in ('armguard.middleware.mfa.OTPRequiredMiddleware',
                           'armguard.middleware.session.SingleSessionMiddleware')]
MIDDLEWARE.append('armguard.offline.middleware.OfflineNodeMiddleware')

DATABASES = {'default': {
    'ENGINE': 'django.db.backends.sqlite3',
    'NAME': DATA_DIR / 'armguard_local.sqlite3',
    'OPTIONS': {'timeout': 30},
}}
CACHES = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'armguard-local'}}
MEDIA_ROOT = DATA_DIR / 'media'
STORAGES = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
}
WHITENOISE_USE_FINDERS = True       # serve static straight from the app (no collectstatic)
WHITENOISE_AUTOREFRESH = False
SESSION_COOKIE_SECURE = False
CSRF_COOKIE_SECURE = False
SECURE_SSL_REDIRECT = False
CSRF_TRUSTED_ORIGINS = ['http://127.0.0.1:8765', 'http://localhost:8765']
ARMGUARD_LOCAL_PORT = int(os.environ.get('ARMGUARD_LOCAL_PORT', '8765'))
ARMGUARD_LOCAL_HASH_FILE = os.environ.get('ARMGUARD_LOCAL_HASH_FILE', '')
