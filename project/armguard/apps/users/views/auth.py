"""Logout and session-keepalive views (split from the monolithic views.py, ARCH-01 fix)."""
from django.contrib.auth import logout
from django.shortcuts import redirect
from django.views.decorators.http import require_POST
from django.contrib.auth.decorators import login_required


@require_POST
def logout_view(request):
    logout(request)
    return redirect('login')


# ---------------------------------------------------------------------------
# Session ping — keeps the session alive when "Stay Logged In" is clicked
# ---------------------------------------------------------------------------

@require_POST
@login_required
def session_ping(request):
    """Touch the session so the cookie expiry is reset. Returns 204 No Content."""
    request.session.modified = True
    from django.http import HttpResponse
    return HttpResponse(status=204)
