"""User list/create/update/delete views and personnel auto-fill helpers.

Split from the monolithic views.py (ARCH-01 fix).
"""
import logging

from django.contrib.auth import get_user_model
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.contrib import messages
from django.views.generic import ListView, CreateView, UpdateView
from django.urls import reverse_lazy
from django.views import View
from django import forms
from django.shortcuts import redirect
from ..models import UserProfile, ROLE_CHOICES, PasswordHistory, AuditLog
from armguard.apps.personnel.models import Personnel
# H1 FIX: Import per-module permission helpers for user management.
from armguard.utils.permissions import can_manage_users as _can_manage_users

_logger = logging.getLogger(__name__)

User = get_user_model()


def _personnel_map(qs):
    """Return a dict mapping pk -> {first, last, pid, afsn} for auto-fill.
    Returned as a plain dict so the template uses |json_script (XSS-safe).
    """
    return {
        str(p['pk']): {'first': p['first_name'], 'last': p['last_name'], 'pid': p['Personnel_ID'], 'afsn': p['AFSN'] or ''}
        for p in qs.values('pk', 'first_name', 'last_name', 'Personnel_ID', 'AFSN')
    }


def _personnel_pid_map(qs):
    """Return a dict mapping Personnel_ID -> pk for QR scan / ID search.
    Returned as a plain dict so the template uses |json_script (XSS-safe).
    """
    return {
        p['Personnel_ID']: str(p['pk'])
        for p in qs.values('pk', 'Personnel_ID')
    }


# ---------------------------------------------------------------------------
# Forms — moved to forms.py (STR-01 fix): every other app keeps its forms in
# a dedicated forms.py; users previously defined these two classes here.
# ---------------------------------------------------------------------------
from ..forms import UserCreateForm, UserUpdateForm


# ---------------------------------------------------------------------------
# Views
# ---------------------------------------------------------------------------

class UserListView(LoginRequiredMixin, UserPassesTestMixin, ListView):
    model                = User
    template_name        = 'users/user_list.html'
    context_object_name  = 'users'
    ordering             = ['username']
    paginate_by          = 25

    def test_func(self):
        return _can_manage_users(self.request.user)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['can_add'] = _can_manage_users(self.request.user)
        ctx['can_edit'] = _can_manage_users(self.request.user)
        try:
            from django_otp.plugins.otp_totp.models import TOTPDevice
            ctx['enrolled_2fa_ids'] = set(
                TOTPDevice.objects.filter(confirmed=True).values_list('user_id', flat=True)
            )
        except Exception:
            ctx['enrolled_2fa_ids'] = set()
        return ctx


class UserCreateView(LoginRequiredMixin, UserPassesTestMixin, CreateView):
    template_name = 'users/user_form.html'
    success_url   = reverse_lazy('user-list')

    def test_func(self):
        return _can_manage_users(self.request.user)

    def get(self, request, *args, **kwargs):
        qs = Personnel.objects.filter(user__isnull=True)
        return self.render_to_response({
            'form': UserCreateForm(), 'action': 'Add',
            'personnel_map':     _personnel_map(qs),
            'personnel_pid_map': _personnel_pid_map(qs),
        })

    def post(self, request, *args, **kwargs):
        form = UserCreateForm(request.POST)
        if form.is_valid():
            cd = form.cleaned_data
            user = User.objects.create_user(
                username   = cd['username'],
                password   = cd['password1'],
                first_name = cd['first_name'],
                last_name  = cd['last_name'],
                email      = cd['email'],
                is_staff   = cd['is_staff'] if request.user.is_superuser else False,
            )
            profile, _ = UserProfile.objects.get_or_create(user=user)
            profile.role = cd['role']
            profile.perm_inventory_view   = cd.get('perm_inventory_view', False)
            profile.perm_inventory_add    = cd.get('perm_inventory_add', False)
            profile.perm_inventory_edit   = cd.get('perm_inventory_edit', False)
            profile.perm_inventory_delete = cd.get('perm_inventory_delete', False)
            profile.perm_personnel_view   = cd.get('perm_personnel_view', False)
            profile.perm_personnel_add    = cd.get('perm_personnel_add', False)
            profile.perm_personnel_edit   = cd.get('perm_personnel_edit', False)
            profile.perm_personnel_delete = cd.get('perm_personnel_delete', False)
            profile.perm_transaction_view   = cd.get('perm_transaction_view', False)
            profile.perm_transaction_create = cd.get('perm_transaction_create', False)
            profile.perm_reports       = cd.get('perm_reports', False)
            profile.perm_print         = cd.get('perm_print', False)
            profile.perm_users_manage  = cd.get('perm_users_manage', False)
            profile.require_2fa = cd.get('require_2fa', True)
            profile.save()
            # G16-EXT: Record initial password in history to prevent immediate reuse.
            PasswordHistory.objects.create(user=user, password_hash=user.password)
            # Link personnel record if selected
            if cd.get('linked_personnel'):
                p = cd['linked_personnel']
                p.user = user
                p.save(update_fields=['user'])
            messages.success(request, f"User '{user.username}' created successfully.")
            return redirect(self.success_url)
        return self.render_to_response({'form': form, 'action': 'Add'})


class UserUpdateView(LoginRequiredMixin, UserPassesTestMixin, UpdateView):
    model         = User
    template_name = 'users/user_form.html'
    success_url   = reverse_lazy('user-list')
    fields        = []   # handled manually

    def test_func(self):
        return _can_manage_users(self.request.user)

    def _make_form(self, data=None):
        user = self.object
        current_role = getattr(getattr(user, 'profile', None), 'role', 'Armorer')
        current_linked = getattr(user, 'personnel', None)  # reverse OneToOne
        current_linked_pk = current_linked.Personnel_ID if current_linked else None
        profile = getattr(user, 'profile', None)
        initial = {
            'first_name':        user.first_name,
            'last_name':         user.last_name,
            'email':             user.email,
            'is_staff':          user.is_staff,
            'is_active':         user.is_active,
            'role':              current_role,
            'linked_personnel':  current_linked_pk,
            'perm_inventory_view':   getattr(profile, 'perm_inventory_view', False),
            'perm_inventory_add':    getattr(profile, 'perm_inventory_add', False),
            'perm_inventory_edit':   getattr(profile, 'perm_inventory_edit', False),
            'perm_inventory_delete': getattr(profile, 'perm_inventory_delete', False),
            'perm_personnel_view':   getattr(profile, 'perm_personnel_view', False),
            'perm_personnel_add':    getattr(profile, 'perm_personnel_add', False),
            'perm_personnel_edit':   getattr(profile, 'perm_personnel_edit', False),
            'perm_personnel_delete': getattr(profile, 'perm_personnel_delete', False),
            'perm_transaction_view':   getattr(profile, 'perm_transaction_view', False),
            'perm_transaction_create': getattr(profile, 'perm_transaction_create', False),
            'perm_reports':      getattr(profile, 'perm_reports', False),
            'perm_print':        getattr(profile, 'perm_print', False),
            'perm_users_manage': getattr(profile, 'perm_users_manage', False),
            'require_2fa':       getattr(profile, 'require_2fa', True),
        }
        if data:
            return UserUpdateForm(data, initial=initial, current_role=current_role,
                                  current_linked_pk=current_linked_pk, current_user=user)
        return UserUpdateForm(initial=initial, current_role=current_role,
                              current_linked_pk=current_linked_pk, current_user=user)

    def get(self, request, *args, **kwargs):
        self.object = self.get_object()
        if self.object.is_superuser and not request.user.is_superuser:
            messages.error(request, "You do not have permission to edit a superuser account.")
            return redirect('user-list')
        current_linked = getattr(self.object, 'personnel', None)
        current_linked_pk = current_linked.Personnel_ID if current_linked else None
        from django.db.models import Q
        qs = Personnel.objects.filter(
            Q(user__isnull=True) | Q(Personnel_ID=current_linked_pk)
        ) if current_linked_pk else Personnel.objects.filter(user__isnull=True)
        return self.render_to_response({
            'form': self._make_form(), 'action': 'Edit', 'edit_user': self.object,
            'personnel_map':     _personnel_map(qs),
            'personnel_pid_map': _personnel_pid_map(qs),
        })

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        if self.object.is_superuser and not request.user.is_superuser:
            messages.error(request, "You do not have permission to edit a superuser account.")
            return redirect('user-list')
        form = self._make_form(request.POST)
        if form.is_valid():
            cd = form.cleaned_data
            self.object.first_name = cd['first_name']
            self.object.last_name  = cd['last_name']
            self.object.email      = cd['email']
            if request.user.is_superuser:
                self.object.is_staff = cd['is_staff']
            self.object.is_active  = cd['is_active']
            if cd['new_password1']:
                self.object.set_password(cd['new_password1'])
            self.object.save()
            # G16-EXT: Record new password in history after successful change.
            if cd['new_password1']:
                PasswordHistory.objects.create(
                    user=self.object, password_hash=self.object.password
                )
            profile, _ = UserProfile.objects.get_or_create(user=self.object)

            # Capture old permission values BEFORE applying changes so we can diff them.
            _PERM_FIELDS = [
                'role',
                'perm_inventory_view', 'perm_inventory_add',
                'perm_inventory_edit', 'perm_inventory_delete',
                'perm_personnel_view', 'perm_personnel_add',
                'perm_personnel_edit', 'perm_personnel_delete',
                'perm_transaction_view', 'perm_transaction_create',
                'perm_reports', 'perm_print', 'perm_users_manage',
                'require_2fa',
            ]
            old_values = {f: getattr(profile, f) for f in _PERM_FIELDS}

            profile.role = cd['role']
            profile.perm_inventory_view   = cd.get('perm_inventory_view', False)
            profile.perm_inventory_add    = cd.get('perm_inventory_add', False)
            profile.perm_inventory_edit   = cd.get('perm_inventory_edit', False)
            profile.perm_inventory_delete = cd.get('perm_inventory_delete', False)
            profile.perm_personnel_view   = cd.get('perm_personnel_view', False)
            profile.perm_personnel_add    = cd.get('perm_personnel_add', False)
            profile.perm_personnel_edit   = cd.get('perm_personnel_edit', False)
            profile.perm_personnel_delete = cd.get('perm_personnel_delete', False)
            profile.perm_transaction_view   = cd.get('perm_transaction_view', False)
            profile.perm_transaction_create = cd.get('perm_transaction_create', False)
            profile.perm_reports       = cd.get('perm_reports', False)
            profile.perm_print         = cd.get('perm_print', False)
            profile.perm_users_manage  = cd.get('perm_users_manage', False)
            profile.require_2fa = cd.get('require_2fa', True)
            profile.save()

            # Write an AuditLog entry for every permission/role change.
            new_values = {f: getattr(profile, f) for f in _PERM_FIELDS}
            changed = {f: (old_values[f], new_values[f]) for f in _PERM_FIELDS if old_values[f] != new_values[f]}
            if changed:
                change_detail = '; '.join(
                    f"{f}: {ov!r} → {nv!r}" for f, (ov, nv) in changed.items()
                )
                try:
                    AuditLog.objects.create(
                        user=request.user,
                        action='UPDATE',
                        model_name='UserProfile',
                        object_pk=str(self.object.pk),
                        message=f"Permission changes on '{self.object.username}': {change_detail}",
                    )
                except Exception:
                    _logger.exception(
                        "Failed to write AuditLog for permission change on user %s",
                        self.object.pk,
                    )
            # Update personnel link: clear old link, set new one
            old_linked = getattr(self.object, 'personnel', None)
            new_linked = cd.get('linked_personnel')   # Personnel instance or None
            if old_linked != new_linked:
                if old_linked:
                    old_linked.user = None
                    old_linked.save(update_fields=['user'])
                if new_linked:
                    new_linked.user = self.object
                    new_linked.save(update_fields=['user'])
            messages.success(request, f"User '{self.object.username}' updated successfully.")
            return redirect(self.success_url)
        return self.render_to_response(
            {'form': form, 'action': 'Edit', 'edit_user': self.object})


class UserDeleteView(LoginRequiredMixin, UserPassesTestMixin, View):
    def test_func(self):
        return _can_manage_users(self.request.user)

    def post(self, request, pk, *args, **kwargs):
        from django.shortcuts import get_object_or_404
        user = get_object_or_404(User, pk=pk)
        if user.is_superuser and not request.user.is_superuser:
            messages.error(request, "You do not have permission to delete a superuser account.")
            return redirect('user-list')
        if user == request.user:
            messages.error(request, "You cannot delete your own account.")
            return redirect('user-list')
        username = user.username
        user.delete()
        messages.success(request, f"User '{username}' deleted.")
        return redirect('user-list')
