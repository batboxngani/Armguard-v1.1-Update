"""Configuration sanity checks (CI paths, Docker, settings overrides)."""
import os
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

REPO = Path(settings.BASE_DIR).parent


class RepoConfigTests(SimpleTestCase):
    def test_ci_paths_exist(self):
        ci = (REPO / '.github' / 'workflows' / 'ci.yml').read_text(encoding='utf-8-sig')
        self.assertIn('working-directory: project', ci)
        self.assertNotIn('final/ARMGUARD_RDS_V1', ci)
        self.assertTrue((REPO / 'requirements.txt').exists())

    def test_dockerfile_binds_all_interfaces_and_sets_hosts(self):
        df = (REPO / 'Dockerfile').read_text(encoding='utf-8-sig')
        self.assertIn('"0.0.0.0:8000"', df)
        self.assertIn('DJANGO_ALLOWED_HOSTS', df)

    def test_setup_bat_does_not_create_migrations(self):
        sb = (REPO / 'setup.bat').read_text(encoding='utf-8-sig', errors='replace')
        self.assertNotIn('makemigrations', sb)

    def test_waitress_pinned_for_local_app(self):
        self.assertIn('waitress', (REPO / 'requirements.txt').read_text(encoding='utf-8-sig'))
