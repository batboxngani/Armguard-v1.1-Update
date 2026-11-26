"""Test settings: server app + offline node together (so the offline tests can call the real server API)."""
from .development import *  # noqa: F401,F403

ARMGUARD_OFFLINE_NODE = False          # don't start the background sync thread in tests
INSTALLED_APPS = [*INSTALLED_APPS, 'armguard.offline']  # noqa: F405
ARMGUARD_LOCAL_ALLOW_HTTP = True
