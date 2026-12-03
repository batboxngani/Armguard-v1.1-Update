"""Views package for apps.users (ARCH-01 fix: split from a single 2000+ line
views.py into focused submodules). Every public name that used to live in
views.py is re-exported here so `from . import views` and `views.<name>`
access patterns used by urls.py (and `from armguard.apps.users.views import
logout_view, OTPSetupView, OTPVerifyView` used by the project urls.py)
continue to work identically.
"""

from .auth import logout_view, session_ping

from .users import (
    _personnel_map,
    _personnel_pid_map,
    UserListView,
    UserCreateView,
    UserUpdateView,
    UserDeleteView,
)

from .otp import (
    UserToggle2FAView,
    UserRevoke2FAView,
    OTPSetupView,
    OTPVerifyView,
)

from .storage import (
    _dir_size,
    _file_size,
    _path_size,
    _fmt,
    _per_record_storage,
    storage_status_json,
    cleanup_orphaned_personnel_media,
)

from .settings import (
    SystemSettingsView,
    manual_backup,
    _group_guard,
    group_add,
    group_rename,
    group_delete,
    squadron_add,
    squadron_rename,
    squadron_delete,
    purpose_add,
    purpose_edit,
    purpose_delete,
    truncate_data,
)

from .simulation import (
    simulate_orex_run,
    _run_orex_background,
    simulate_orex_status_json,
    simulate_orex_reset,
    simulate_orex_results,
)

# STR-01 fix (already applied): UserCreateForm/UserUpdateForm live in
# apps/users/forms.py. Re-exported here so `views.UserCreateForm` /
# `views.UserUpdateForm` keep resolving for any caller that reached them
# through the views module.
from ..forms import UserCreateForm, UserUpdateForm

__all__ = [
    'logout_view', 'session_ping',
    '_personnel_map', '_personnel_pid_map',
    'UserListView', 'UserCreateView', 'UserUpdateView', 'UserDeleteView',
    'UserToggle2FAView', 'UserRevoke2FAView', 'OTPSetupView', 'OTPVerifyView',
    '_dir_size', '_file_size', '_path_size', '_fmt', '_per_record_storage',
    'storage_status_json', 'cleanup_orphaned_personnel_media',
    'SystemSettingsView', 'manual_backup', '_group_guard',
    'group_add', 'group_rename', 'group_delete',
    'squadron_add', 'squadron_rename', 'squadron_delete',
    'purpose_add', 'purpose_edit', 'purpose_delete', 'truncate_data',
    'simulate_orex_run', '_run_orex_background', 'simulate_orex_status_json',
    'simulate_orex_reset', 'simulate_orex_results',
    'UserCreateForm', 'UserUpdateForm',
]
