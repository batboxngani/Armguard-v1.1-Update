"""
G12 FIX: Read-only DRF viewsets for the ARMGUARD API.
G13 FIX: LastModifiedView — lightweight polling endpoint used by the
         frontend to detect inventory/transaction changes without Redis
         or Django Channels.
S01 FIX: ThrottledObtainAuthToken — 5 requests/minute throttle on token
         auth endpoint to prevent API credential brute-forcing.

API-1 FIX: Filtering, search, and ordering enabled per viewset so consumers
           can query (e.g. ?transaction_type=Withdrawal&ordering=-timestamp)
           instead of paging the whole dataset client-side.
API-2 FIX: TransactionViewSet uses CursorPagination (stable on the append-heavy,
           always-time-ordered transaction table) instead of offset pagination.

All viewsets are read-only (list + retrieve).  Write operations are
intentionally excluded — all mutations must go through the UI to
preserve business-rule enforcement (select_for_update, audit log, etc.).

Access requires a valid session (IsAuthenticated) so the API cannot be
used by anonymous callers.  Token auth is included as an alternative
to session auth for headless clients (CI dashboards, audit scripts).
"""
from django.db.models import Max
from django.utils import timezone
from rest_framework import viewsets, permissions, mixins, filters
from rest_framework.pagination import CursorPagination
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.authtoken.views import ObtainAuthToken
from rest_framework.throttling import AnonRateThrottle, UserRateThrottle

from armguard.apps.inventory.models import Pistol, Rifle
from armguard.apps.personnel.models import Personnel
from armguard.apps.transactions.models import Transaction

from .serializers import (
    PistolSerializer,
    RifleSerializer,
    PersonnelSerializer,
    TransactionSerializer,
)


class _PiiRateThrottle(UserRateThrottle):
    """Conservative throttle for endpoints exposing military PII.

    Limits authenticated users to 60 requests/hour (vs the default 30/minute
    global user throttle).  This prevents bulk scraping of Personnel and
    Transaction records while still allowing legitimate audit-script usage.
    """
    scope = 'pii'


class _TransactionCursorPagination(CursorPagination):
    """API-2 FIX: Cursor pagination for the append-heavy Transaction table.

    Offset/PageNumber pagination on an ever-growing, always-time-ordered table
    degrades (SQLite scans skipped rows) and can skip/duplicate rows when new
    records arrive between page fetches.  Cursor pagination is O(1) at any depth
    and stable under concurrent inserts.  Ordered newest-first to match the
    previous ``order_by('-timestamp')`` behaviour.
    """
    page_size = 50
    ordering = '-timestamp'


class _ReadOnlyModelViewSet(
    mixins.RetrieveModelMixin,
    mixins.ListModelMixin,
    viewsets.GenericViewSet,
):
    """Base class: list + retrieve only, no create/update/delete."""
    permission_classes = [permissions.IsAdminUser]


class PistolViewSet(_ReadOnlyModelViewSet):
    serializer_class = PistolSerializer
    queryset = Pistol.objects.all().order_by('item_id')
    # API-1 FIX: query support. filterset_fields is honoured only when
    # django-filter is installed (see settings guard); ordering/search always work.
    filterset_fields = ['item_status', 'item_condition', 'model']
    search_fields = ['item_id', 'item_number', 'serial_number', 'model']
    ordering_fields = ['item_id', 'item_number', 'model', 'item_status', 'created']
    ordering = ['item_id']


class RifleViewSet(_ReadOnlyModelViewSet):
    serializer_class = RifleSerializer
    queryset = Rifle.objects.all().order_by('item_id')
    filterset_fields = ['item_status', 'item_condition', 'model']
    search_fields = ['item_id', 'item_number', 'serial_number', 'model']
    ordering_fields = ['item_id', 'item_number', 'model', 'item_status', 'created']
    ordering = ['item_id']


class PersonnelViewSet(_ReadOnlyModelViewSet):
    # F5 FIX: Restrict to is_staff users only — Personnel records contain military PII
    # (full names, ranks, service IDs). Token-authenticated audit clients must have
    # is_staff=True to access this viewset.
    permission_classes = [permissions.IsAdminUser]
    # Strict per-user throttle: 60 req/hour for PII endpoints.
    throttle_classes = [_PiiRateThrottle]
    serializer_class = PersonnelSerializer
    queryset = Personnel.objects.all().order_by('Personnel_ID')
    # API-1 FIX: allow filtering by status/group and searching by name/ID/rank.
    filterset_fields = ['status', 'group', 'rank']
    search_fields = ['Personnel_ID', 'first_name', 'last_name', 'rank', 'AFSN']
    ordering_fields = ['Personnel_ID', 'last_name', 'first_name', 'rank', 'status']
    ordering = ['Personnel_ID']


class TransactionViewSet(_ReadOnlyModelViewSet):
    # F5 FIX (extended): Transaction logs contain operational security records
    # (who holds which weapon, when, under which issuance type). Restrict to
    # is_staff users only, consistent with PersonnelViewSet.
    permission_classes = [permissions.IsAdminUser]
    # Strict per-user throttle: 60 req/hour for PII endpoints.
    throttle_classes = [_PiiRateThrottle]
    # API-2 FIX: cursor pagination (stable + fast on the time-ordered table).
    pagination_class = _TransactionCursorPagination
    serializer_class = TransactionSerializer
    queryset = (
        Transaction.objects
        .select_related('personnel', 'pistol', 'rifle')
        .order_by('-timestamp')
    )
    # API-1 FIX: the most common audit queries — by person, type, issuance, purpose.
    filterset_fields = [
        'transaction_type',
        'issuance_type',
        'purpose',
    ]
    search_fields = [
        'personnel__Personnel_ID',
        'pistol__item_id',
        'rifle__item_id',
    ]
    # Ordering restricted to timestamp so the cursor-pagination ordering stays valid.
    ordering_fields = ['timestamp']
    ordering = ['-timestamp']


class LastModifiedView(APIView):
    """
    G13 FIX: Returns the ISO-8601 timestamp of the most recent change
    across all transaction records.  The frontend polls this every 30 s
    and shows a toast notification when the value advances.

    API-4 FIX: The aggregate now also considers the latest inventory edit
    (Pistol/Rifle ``updated``) so direct status/condition changes made on an
    item — not just transactions — advance the polled timestamp.  Still a
    handful of cheap MAX-aggregate queries on indexed columns; no Redis or
    Channels required.

    GET /api/v1/last-modified/
    Response: { "last_modified": "2026-03-09T14:32:01Z", "now": "..." }
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        candidates = [
            Transaction.objects.aggregate(ts=Max('updated_at'))['ts'],
            Pistol.objects.aggregate(ts=Max('updated'))['ts'],
            Rifle.objects.aggregate(ts=Max('updated'))['ts'],
        ]
        candidates = [t for t in candidates if t is not None]
        ts = max(candidates) if candidates else None
        # F10 FIX: Use fixed-width UTC format (no microseconds, no TZ-offset variation)
        # so the JS string-equality comparison is stable across deployments.
        last_modified = ts.strftime('%Y-%m-%dT%H:%M:%SZ') if ts else None
        return Response({
            'last_modified': last_modified,
            'now': timezone.now().strftime('%Y-%m-%dT%H:%M:%SZ'),
        })


class _TokenAuthThrottle(AnonRateThrottle):
    """S01 FIX: 5/minute scope for the token acquisition endpoint."""
    scope = 'token_auth'


class ThrottledObtainAuthToken(ObtainAuthToken):
    """
    S01 FIX: Drop-in replacement for obtain_auth_token that enforces an
    explicit 5-requests-per-minute throttle per source IP.

    The default DRF obtain_auth_token view carries no throttle class,
    leaving the endpoint open to credential brute-forcing.  This subclass
    replaces it — all other behaviour (token creation, JSON response) is
    unchanged.
    """
    throttle_classes = [_TokenAuthThrottle]
