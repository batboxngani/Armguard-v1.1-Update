"""
Forms for the users app.

STR-01 fix: previously UserCreateForm and UserUpdateForm were defined at the
top of views.py. Every other app (inventory, personnel, transactions, camera)
keeps its forms in a dedicated forms.py — this module brings users into line
with that convention. No behavioral change: these are the same classes,
moved verbatim.
"""
from django import forms
from django.contrib.auth import get_user_model

from .models import ROLE_CHOICES
from armguard.apps.personnel.models import Personnel

User = get_user_model()


class _PersonnelChoiceField(forms.ModelChoiceField):
    """ModelChoiceField that displays rank + full name + AFSN + Personnel_ID."""
    def label_from_instance(self, obj):
        return f"{obj.get_rank_display()} {obj.first_name} {obj.last_name} — {obj.AFSN} | {obj.Personnel_ID}"


class UserCreateForm(forms.Form):
    username    = forms.CharField(max_length=150, widget=forms.TextInput(attrs={'autocomplete': 'username'}))
    first_name  = forms.CharField(max_length=150, required=False, widget=forms.TextInput(attrs={'autocomplete': 'given-name'}))
    last_name   = forms.CharField(max_length=150, required=False, widget=forms.TextInput(attrs={'autocomplete': 'family-name'}))
    email       = forms.EmailField(required=False, widget=forms.EmailInput(attrs={'autocomplete': 'email'}))
    role         = forms.ChoiceField(choices=ROLE_CHOICES)
    is_staff     = forms.BooleanField(required=False, label='Staff (Django admin access)')
    # Per-module permission flags (fine-tune after assigning a Role Group)
    perm_inventory_view   = forms.BooleanField(required=False, label='Can view inventory', initial=False)
    perm_inventory_add    = forms.BooleanField(required=False, label='Can add inventory records', initial=False)
    perm_inventory_edit   = forms.BooleanField(required=False, label='Can edit inventory records', initial=False)
    perm_inventory_delete = forms.BooleanField(required=False, label='Can delete inventory records', initial=False)
    perm_personnel_view   = forms.BooleanField(required=False, label='Can view personnel', initial=False)
    perm_personnel_add    = forms.BooleanField(required=False, label='Can add personnel records', initial=False)
    perm_personnel_edit   = forms.BooleanField(required=False, label='Can edit personnel records', initial=False)
    perm_personnel_delete = forms.BooleanField(required=False, label='Can delete personnel records', initial=False)
    perm_transaction_view   = forms.BooleanField(required=False, label='Can view transactions', initial=False)
    perm_transaction_create = forms.BooleanField(required=False, label='Can create transactions', initial=False)
    perm_reports       = forms.BooleanField(required=False, label='Can view reports', initial=False)
    perm_print         = forms.BooleanField(required=False, label='Can access Print module (ID cards, item tags, PDFs)', initial=False)
    perm_users_manage  = forms.BooleanField(required=False, label='Can manage user accounts', initial=False)
    require_2fa        = forms.BooleanField(required=False, label='Require 2FA for this user', initial=True)
    password1   = forms.CharField(widget=forms.PasswordInput(attrs={'autocomplete': 'new-password'}), label='Password')
    password2   = forms.CharField(widget=forms.PasswordInput(attrs={'autocomplete': 'new-password'}), label='Confirm password')
    linked_personnel = _PersonnelChoiceField(
        queryset=Personnel.objects.filter(user__isnull=True).order_by('last_name', 'first_name'),
        required=False,
        empty_label='— No linked personnel —',
        label='Link to Personnel Record',
        help_text='Optionally link this account to an existing personnel record.',
    )

    def clean_username(self):
        uname = self.cleaned_data['username'].strip()
        if User.objects.filter(username=uname).exists():
            raise forms.ValidationError('A user with that username already exists.')
        return uname

    def clean(self):
        from django.contrib.auth.password_validation import validate_password
        from django.core.exceptions import ValidationError as DjangoValidationError
        cd = super().clean()
        p1, p2 = cd.get('password1', ''), cd.get('password2', '')
        if p1 and p2 and p1 != p2:
            self.add_error('password2', 'Passwords do not match.')
        elif p1:
            try:
                validate_password(p1)
            except DjangoValidationError as e:
                self.add_error('password1', e)
        return cd


class UserUpdateForm(forms.Form):
    first_name    = forms.CharField(max_length=150, required=False, widget=forms.TextInput(attrs={'autocomplete': 'given-name'}))
    last_name     = forms.CharField(max_length=150, required=False, widget=forms.TextInput(attrs={'autocomplete': 'family-name'}))
    email         = forms.EmailField(required=False, widget=forms.EmailInput(attrs={'autocomplete': 'email'}))
    role          = forms.ChoiceField(choices=ROLE_CHOICES)
    is_staff      = forms.BooleanField(required=False, label='Staff (Django admin access)')
    is_active     = forms.BooleanField(required=False, label='Active', initial=True)
    # Per-module permission flags (fine-tune after assigning a Role Group)
    perm_inventory_view   = forms.BooleanField(required=False, label='Can view inventory')
    perm_inventory_add    = forms.BooleanField(required=False, label='Can add inventory records')
    perm_inventory_edit   = forms.BooleanField(required=False, label='Can edit inventory records')
    perm_inventory_delete = forms.BooleanField(required=False, label='Can delete inventory records')
    perm_personnel_view   = forms.BooleanField(required=False, label='Can view personnel')
    perm_personnel_add    = forms.BooleanField(required=False, label='Can add personnel records')
    perm_personnel_edit   = forms.BooleanField(required=False, label='Can edit personnel records')
    perm_personnel_delete = forms.BooleanField(required=False, label='Can delete personnel records')
    perm_transaction_view   = forms.BooleanField(required=False, label='Can view transactions')
    perm_transaction_create = forms.BooleanField(required=False, label='Can create transactions')
    perm_reports       = forms.BooleanField(required=False, label='Can view reports')
    perm_print         = forms.BooleanField(required=False, label='Can access Print module (ID cards, item tags, PDFs)')
    perm_users_manage  = forms.BooleanField(required=False, label='Can manage user accounts')
    require_2fa        = forms.BooleanField(required=False, label='Require 2FA for this user')
    new_password1 = forms.CharField(widget=forms.PasswordInput(attrs={'autocomplete': 'new-password'}), required=False,
                                    label='New password',
                                    help_text='Leave blank to keep current password.')
    new_password2 = forms.CharField(widget=forms.PasswordInput(attrs={'autocomplete': 'new-password'}), required=False,
                                    label='Confirm new password')
    linked_personnel = _PersonnelChoiceField(
        queryset=Personnel.objects.none(),   # overridden in __init__
        required=False,
        empty_label='— No linked personnel —',
        label='Link to Personnel Record',
        help_text='Optionally link this account to a personnel record.',
    )

    def __init__(self, *args, current_role=None, current_linked_pk=None, current_user=None, **kwargs):
        self._user = current_user
        super().__init__(*args, **kwargs)
        # Preserve unknown role values (e.g. legacy 'Viewer') so saving doesn't overwrite them
        if current_role:
            known = [c[0] for c in ROLE_CHOICES]
            if current_role not in known:
                self.fields['role'].choices = [(current_role, current_role)] + list(ROLE_CHOICES)
        # Queryset: unlinked + whichever is currently linked to this user
        qs = Personnel.objects.filter(user__isnull=True)
        if current_linked_pk:
            from django.db.models import Q
            qs = Personnel.objects.filter(Q(user__isnull=True) | Q(Personnel_ID=current_linked_pk))
        self.fields['linked_personnel'].queryset = qs.order_by('last_name', 'first_name')

    def clean(self):
        from django.contrib.auth.password_validation import validate_password
        from django.core.exceptions import ValidationError as DjangoValidationError
        cd = super().clean()
        p1, p2 = cd.get('new_password1', ''), cd.get('new_password2', '')
        if p1 and p1 != p2:
            self.add_error('new_password2', 'Passwords do not match.')
        elif p1:
            try:
                validate_password(p1, self._user)
            except DjangoValidationError as e:
                self.add_error('new_password1', e)
        return cd
