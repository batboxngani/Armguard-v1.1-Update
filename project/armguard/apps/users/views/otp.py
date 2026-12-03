"""2FA/TOTP enrollment & verification, and per-user 2FA toggle/revoke views.

Split from the monolithic views.py (ARCH-01 fix).
"""
import logging

from django.contrib.auth import get_user_model
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib import messages
from django.urls import reverse_lazy
from django.views import View
from django.shortcuts import redirect
from django.utils.http import url_has_allowed_host_and_scheme
from ..models import UserProfile, AuditLog, _get_client_ip, _get_user_agent

_logger = logging.getLogger(__name__)

User = get_user_model()


class UserToggle2FAView(LoginRequiredMixin, View):
    """Toggle the per-user require_2fa flag. Requires edit permission."""

    def post(self, request, pk, *args, **kwargs):
        req_profile = getattr(request.user, 'profile', None)
        if not request.user.is_superuser and not (req_profile and req_profile.perm_users_manage):
            messages.error(request, 'You do not have permission to change 2FA settings.')
            return redirect('user-list')
        from django.shortcuts import get_object_or_404
        target = get_object_or_404(User, pk=pk)
        if target.is_superuser:
            messages.error(request, 'Cannot change 2FA requirements for a superuser account.')
            return redirect('user-list')
        target_profile, _ = UserProfile.objects.get_or_create(user=target)
        target_profile.require_2fa = not target_profile.require_2fa
        target_profile.save(update_fields=['require_2fa'])
        state = 'required' if target_profile.require_2fa else 'exempted'
        messages.success(request, f"2FA is now {state} for \u2018{target.username}\u2019.")
        return redirect('user-list')


class UserRevoke2FAView(LoginRequiredMixin, View):
    """Superuser-only: delete all confirmed TOTP devices for a target user."""

    def post(self, request, pk, *args, **kwargs):
        if not request.user.is_superuser:
            messages.error(request, 'Only superusers can revoke 2FA devices.')
            return redirect('user-list')
        from django.shortcuts import get_object_or_404
        from django_otp.plugins.otp_totp.models import TOTPDevice
        from django_otp.plugins.otp_static.models import StaticDevice
        target = get_object_or_404(User, pk=pk)
        deleted_totp, _ = TOTPDevice.objects.filter(user=target).delete()
        deleted_static, _ = StaticDevice.objects.filter(user=target).delete()
        total = deleted_totp + deleted_static
        if total:
            messages.success(request, f"2FA device(s) revoked for '{target.username}'. They will be prompted to re-enroll on next login.")
        else:
            messages.info(request, f"No 2FA devices were enrolled for '{target.username}'.")
        return redirect('user-list')


# ---------------------------------------------------------------------------
# G15 FIX: TOTP multi-factor authentication views
# ---------------------------------------------------------------------------

import base64
import io
import qrcode
from django_otp.plugins.otp_totp.models import TOTPDevice
from django_otp import login as otp_login, match_token


class OTPSetupView(LoginRequiredMixin, View):
    """
    Enroll a TOTP device for the current user.

    GET  → generates a new (unconfirmed) TOTPDevice, renders QR code.
    POST → accepts the first token; if correct, marks device confirmed and
           redirects to OTP verify (which logs in with the device straight away).
    """
    template_name = 'registration/otp_setup.html'

    def get(self, request):
        # Delete any leftover unconfirmed device from a previous aborted setup.
        TOTPDevice.objects.filter(user=request.user, confirmed=False).delete()
        device = TOTPDevice.objects.create(
            user=request.user,
            name=f'{request.user.username}-totp',
            confirmed=False,
        )
        qr_uri = device.config_url   # otpauth:// URI for the authenticator app
        qr_img = qrcode.make(qr_uri)
        buf = io.BytesIO()
        qr_img.save(buf, format='PNG')
        qr_b64 = base64.b64encode(buf.getvalue()).decode()
        return self._render(request, device=device, qr_b64=qr_b64, error=None)

    def post(self, request):
        device = TOTPDevice.objects.filter(user=request.user, confirmed=False).first()
        if not device:
            return redirect('otp-setup')
        token = request.POST.get('token', '').strip()
        if device.verify_token(token):
            device.confirmed = True
            device.save(update_fields=['confirmed'])
            otp_login(request, device)           # marks session as OTP-verified
            request.session['_otp_step_done'] = True  # bypass OTPRequiredMiddleware fast-path
            messages.success(request, 'Two-factor authentication enabled. You are now signed in.')
            _next = request.POST.get('next') or ''
            if _next and url_has_allowed_host_and_scheme(_next, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
                return redirect(_next)
            return redirect('dashboard')
        # Wrong token — regenerate QR so the user can retry.
        qr_img = qrcode.make(device.config_url)
        buf = io.BytesIO()
        qr_img.save(buf, format='PNG')
        qr_b64 = base64.b64encode(buf.getvalue()).decode()
        return self._render(request, device=device, qr_b64=qr_b64,
                            error='Invalid code. Please try again.')

    def _render(self, request, device, qr_b64, error):
        from django.shortcuts import render
        return render(request, self.template_name, {
            'device': device, 'qr_b64': qr_b64, 'error': error,
            'next': request.GET.get('next') or request.POST.get('next', ''),
        })


class OTPVerifyView(LoginRequiredMixin, View):
    """
    Verify the TOTP token for an already-enrolled device.

    GET  → renders token form.
    POST → verifies token; on success marks session as OTP-verified.
    """
    template_name = 'registration/otp_verify.html'

    def get(self, request):
        # If user has no confirmed device, send them to setup.
        if not TOTPDevice.objects.filter(user=request.user, confirmed=True).exists():
            setup_url = reverse_lazy('otp-setup')
            next_url = request.GET.get('next', '')
            return redirect(f'{setup_url}?next={next_url}')
        return self._render(request, error=None)

    def post(self, request):
        token = request.POST.get('token', '').strip()
        device = match_token(request.user, token)
        if device is not None:
            otp_login(request, device)
            # Mark OTP step as completed in the session so OTPRequiredMiddleware
            # can fast-path on subsequent requests without re-calling is_verified().
            request.session['_otp_step_done'] = True
            _next = request.POST.get('next') or ''
            if _next and url_has_allowed_host_and_scheme(_next, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
                return redirect(_next)
            return redirect('dashboard')
        # Wrong code — record in AuditLog so security reviewers can see 2FA bypass attempts.
        try:
            AuditLog.objects.create(
                user=request.user,
                action='OTP_FAILED',
                model_name='User',
                object_pk=str(request.user.pk),
                message=f"OTP verification failed for '{request.user.username}'.",
                ip_address=_get_client_ip(request),
                user_agent=_get_user_agent(request),
            )
        except Exception:
            _logger.warning("Failed to write OTP_FAILED AuditLog for user %s", request.user.pk)
        return self._render(request, error='Invalid code. Please try again.')

    def _render(self, request, error):
        from django.shortcuts import render
        return render(request, self.template_name, {
            'error': error,
            'next': request.GET.get('next') or request.POST.get('next', ''),
        })
