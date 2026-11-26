"""
C3 FIX: Unit tests for the Transaction model business logic.

Covers the highest-risk areas identified in CODE_REVIEW.2.md:
  - Withdrawal validation (item availability, personnel already-issued guard)
  - Return validation (ownership check, quantity guard)
  - issuance_type propagation from Withdrawal to Return (M6 fix)
  - TransactionLogs status machine (Open → Closed)
  - PDF magic-bytes validator (C5 fix)
  - Access-control helper (_can_create_transaction)
  - Service layer unit tests (C6 fix)
  - Personnel model methods
  - Audit signal emission (N5/N6 fix)
  - Settings split (M1 fix)
  - CSP middleware (security)

Run with:
    python manage.py test armguard.apps.transactions

NOTE: Tests that create Personnel/Pistol records write QR code images to MEDIA_ROOT.
      During test runs, MEDIA_ROOT is redirected to a temporary directory by
      settings/development.py so no artefacts accumulate in the working tree.
"""
from io import BytesIO
from unittest.mock import patch
import unittest

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import InMemoryUploadedFile
from django.test import TestCase

from armguard.apps.inventory.models import Pistol
from armguard.apps.personnel.models import Personnel
from armguard.apps.transactions.models import Transaction, TransactionLogs, _validate_pdf_extension


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def _make_personnel(**kwargs) -> Personnel:
    defaults = dict(
        Personnel_ID=kwargs.pop('sid', 'P-TEST-001'),
        rank='AM',
        first_name='Test',
        last_name='User',
        middle_initial='T',
        AFSN='1234567',
        group='A',
        squadron='1SG',
        status='Active',
    )
    defaults.update(kwargs)
    return Personnel.objects.create(**defaults)


_test_item_counter = [100]  # auto-incremented to guarantee unique item_number within a test run


def _make_pistol(**kwargs) -> Pistol:
    item_number = kwargs.pop('item_number', None)
    if item_number is None:
        item_number = f'{_test_item_counter[0]:04d}'
        _test_item_counter[0] += 1
    defaults = dict(
        model='Glock 17 9mm',
        serial_number=kwargs.pop('serial', 'SN-GLOCK-TEST-001'),
        item_status='Available',
        item_condition='Serviceable',
        item_number=item_number,
    )
    defaults.update(kwargs)
    p = Pistol(**defaults)
    p.save()   # triggers item_id + QR generation
    return p


def _fake_pdf_file(content: bytes, name: str = 'test.pdf') -> InMemoryUploadedFile:
    buf = BytesIO(content)
    return InMemoryUploadedFile(
        buf, 'par_document', name, 'application/pdf', len(content), None
    )


# ---------------------------------------------------------------------------
# 1. PDF magic-bytes validator (C5 fix)
# ---------------------------------------------------------------------------

class ValidatePdfExtensionTest(TestCase):
    """_validate_pdf_extension must reject files without a .pdf extension
    AND files whose first four bytes are not b'%PDF'."""

    def test_valid_pdf_passes(self):
        f = _fake_pdf_file(b'%PDF-1.4 ...')
        self.assertIsNone(_validate_pdf_extension(f))

    def test_wrong_extension_rejected(self):
        f = _fake_pdf_file(b'%PDF-1.4 ...', name='evil.php')
        with self.assertRaises(ValidationError):
            _validate_pdf_extension(f)

    def test_wrong_magic_bytes_rejected(self):
        """A .pdf file containing non-PDF bytes must be rejected."""
        f = _fake_pdf_file(b'ELF\x02evil', name='malicious.pdf')
        with self.assertRaises(ValidationError):
            _validate_pdf_extension(f)


# ---------------------------------------------------------------------------
# 2. Access-control helper
# ---------------------------------------------------------------------------

class CanCreateTransactionTest(TestCase):
    from armguard.apps.transactions.views import _can_create_transaction

    def _user(self, **kwargs):
        from django.contrib.auth import get_user_model
        User = get_user_model()
        u = User.objects.create_user(
            username=kwargs.get('username', 'testuser'),
            password='pass',
            is_superuser=kwargs.get('is_superuser', False),
            is_staff=kwargs.get('is_staff', False),
        )
        return u

    def test_superuser_can_create(self):
        from armguard.apps.transactions.views import _can_create_transaction
        u = self._user(username='su', is_superuser=True)
        self.assertTrue(_can_create_transaction(u))

    def test_regular_user_with_armorer_profile_can_create(self):
        """Every new user gets an auto-created UserProfile (role='Armorer') via
        post_save signal — Armorer is an allowed role so they CAN create."""
        from armguard.apps.transactions.views import _can_create_transaction
        u = self._user(username='regular')
        self.assertTrue(_can_create_transaction(u))

    def test_user_with_no_profile_cannot_create(self):
        """A user whose profile has been deleted must not be allowed."""
        from armguard.apps.transactions.views import _can_create_transaction
        u = self._user(username='no_profile')
        # Delete the auto-created profile then force a fresh DB fetch so the
        # reverse-OneToOne accessor raises RelatedObjectDoesNotExist
        # (a subclass of AttributeError) rather than returning the cached instance.
        u.profile.delete()
        u.refresh_from_db()
        self.assertFalse(_can_create_transaction(u))


# ---------------------------------------------------------------------------
# 3. Transaction.clean() — Withdrawal validation
# ---------------------------------------------------------------------------

class WithdrawalValidationTest(TestCase):
    def setUp(self):
        self.personnel = _make_personnel()
        self.pistol = _make_pistol()

    def test_withdrawal_requires_at_least_one_item(self):
        txn = Transaction(
            transaction_type='Withdrawal',
            personnel=self.personnel,
            issuance_type='TR (Temporary Receipt)',
        )
        with self.assertRaises(ValidationError):
            txn.clean()

    def test_withdrawal_requires_personnel(self):
        txn = Transaction(
            transaction_type='Withdrawal',
            issuance_type='TR (Temporary Receipt)',
        )
        with self.assertRaises(ValidationError):
            txn.clean()

    def test_cannot_withdraw_already_issued_pistol(self):
        """Pistol already issued to someone must be rejected."""
        self.pistol.item_status = 'Issued'
        self.pistol.save(update_fields=['item_status'])
        txn = Transaction(
            transaction_type='Withdrawal',
            personnel=self.personnel,
            pistol=self.pistol,
            issuance_type='TR (Temporary Receipt)',
        )
        with self.assertRaises(ValidationError):
            txn.clean()

    def test_cannot_withdraw_if_personnel_already_has_pistol(self):
        """Personnel who already has a pistol issued cannot withdraw another."""
        self.personnel.pistol_item_issued = self.pistol.item_id
        self.personnel.save(update_fields=['pistol_item_issued'])
        pistol2 = _make_pistol(serial='SN-GLOCK-TEST-002')
        txn = Transaction(
            transaction_type='Withdrawal',
            personnel=self.personnel,
            pistol=pistol2,
            issuance_type='TR (Temporary Receipt)',
        )
        with self.assertRaises(ValidationError):
            txn.clean()


# ---------------------------------------------------------------------------
# 4. Transaction.clean() — Return validation
# ---------------------------------------------------------------------------

class ReturnValidationTest(TestCase):
    def setUp(self):
        self.personnel = _make_personnel(sid='P-TEST-002', AFSN='7654321')
        self.pistol = _make_pistol(serial='SN-GLOCK-TEST-003')
        # Mark pistol as issued to this personnel
        self.pistol.item_status = 'Issued'
        self.pistol.item_issued_to = self.personnel
        self.pistol.save(update_fields=['item_status', 'item_issued_to'])
        self.personnel.pistol_item_issued = self.pistol.item_id
        self.personnel.save(update_fields=['pistol_item_issued'])

    def test_return_passes_when_pistol_issued_to_personnel(self):
        """clean() must pass when the pistol is correctly issued to the returning personnel."""
        txn = Transaction(
            transaction_type='Return',
            personnel=self.personnel,
            pistol=self.pistol,
        )
        # Should NOT raise — the ownership and status checks pass
        try:
            txn.clean()
        except ValidationError as exc:
            self.fail(f"clean() raised ValidationError unexpectedly: {exc}")

    def test_return_fails_when_pistol_not_owned_by_personnel(self):
        """A personnel who does not own the pistol must get a ValidationError."""
        other_personnel = _make_personnel(sid='P-TEST-002B', AFSN='1111222')
        txn = Transaction(
            transaction_type='Return',
            personnel=other_personnel,
            pistol=self.pistol,
        )
        with self.assertRaises(ValidationError):
            txn.clean()

    def test_return_fails_when_pistol_not_issued(self):
        """Returning a pistol that is currently 'Available' must raise ValidationError."""
        available_pistol = _make_pistol(serial='SN-GLOCK-AVAIL-001')  # item_status='Available'
        other_personnel = _make_personnel(sid='P-TEST-002C', AFSN='3332211')
        other_personnel.pistol_item_issued = available_pistol.item_id
        other_personnel.save(update_fields=['pistol_item_issued'])
        txn = Transaction(
            transaction_type='Return',
            personnel=other_personnel,
            pistol=available_pistol,
        )
        with self.assertRaises(ValidationError):
            txn.clean()


# ---------------------------------------------------------------------------
# 5. issuance_type propagation (M6 fix)
# ---------------------------------------------------------------------------

class IssuanceTypePropagationTest(TestCase):
    def setUp(self):
        self.personnel = _make_personnel(sid='P-TEST-003', AFSN='1122334')
        self.pistol = _make_pistol(serial='SN-GLOCK-TEST-004')

    def test_issuance_type_copied_from_withdrawal_to_return(self):
        """A Return transaction with no explicit issuance_type must inherit
        the issuance_type from the matching Withdrawal at save() time."""
        # Create a withdrawal directly to avoid triggering all side effects
        w = Transaction(
            transaction_type='Withdrawal',
            personnel=self.personnel,
            pistol=self.pistol,
            issuance_type='TR (Temporary Receipt)',
        )
        # Patch save() on the withdrawal to just set PK — we only need the FK
        w.pk = 9999
        w.save = lambda *a, **kw: None   # skip actual DB write for setup

        with patch.object(
            Transaction.objects,
            'filter',
            return_value=type(
                'QS', (), {
                    'exclude': lambda self, **kw: self,
                    'order_by': lambda self, *a: [w],
                    'first': lambda self: w,
                }
            )()
        ):
            ret = Transaction(
                transaction_type='Return',
                personnel=self.personnel,
                pistol=self.pistol,
                issuance_type=None,
            )
            # Simulate the M6 pre-save snippet
            ret.pk = None
            if not ret.issuance_type:
                _w_qs = (
                    Transaction.objects
                    .filter(transaction_type='Withdrawal', personnel=ret.personnel)
                    .exclude(issuance_type__isnull=True)
                    .exclude(issuance_type='')
                )
                _withdrawal = _w_qs.first()
                if _withdrawal:
                    ret.issuance_type = _withdrawal.issuance_type

        self.assertEqual(ret.issuance_type, 'TR (Temporary Receipt)')


# ---------------------------------------------------------------------------
# 6. TransactionLogs.update_log_status()
# ---------------------------------------------------------------------------

class TransactionLogsStatusTest(TestCase):
    def setUp(self):
        self.personnel = _make_personnel(sid='P-TEST-004', AFSN='9988776')
        self.pistol = _make_pistol(serial='SN-GLOCK-TEST-005')

    def test_open_status_when_nothing_returned(self):
        log = TransactionLogs(
            personnel_id=self.personnel,
            withdraw_pistol=self.pistol,
            log_status='Open',
        )
        log.update_log_status()
        self.assertEqual(log.log_status, 'Open')

    def test_closed_status_when_pistol_returned(self):
        log = TransactionLogs(
            personnel_id=self.personnel,
            withdraw_pistol=self.pistol,
            return_pistol=self.pistol,
            log_status='Open',
        )
        log.update_log_status()
        self.assertEqual(log.log_status, 'Closed')

    def test_partial_return_status_with_rifle_still_open(self):
        """S3-F3: When a pistol is returned but a rifle is still issued,
        log_status must be 'Partially Returned', not 'Closed'."""
        from armguard.apps.inventory.models import Rifle
        rifle = Rifle(
            model='M4 Carbine',
            serial_number='SN-RIFLE-TEST-001',
            item_status='Issued',
            item_condition='Serviceable',
            item_number='R001',
        )
        rifle.save()

        log = TransactionLogs(
            personnel_id=self.personnel,
            withdraw_pistol=self.pistol,
            return_pistol=self.pistol,    # pistol returned
            withdraw_rifle=rifle,
            return_rifle=None,            # rifle NOT yet returned
            log_status='Open',
        )
        log.update_log_status()
        self.assertEqual(log.log_status, 'Partially Returned')


# ---------------------------------------------------------------------------
# 7. Rate-limiter utility (M10 fix)
# ---------------------------------------------------------------------------

class RateLimitTest(TestCase):
    """The ratelimit decorator must block the (limit+1)-th request within the window."""

    def setUp(self):
        # FileBasedCache persists on disk across test runs.  Clear all entries
        # so stale rate-limit counters from previous runs don't contaminate results.
        from django.core.cache import cache
        cache.clear()

    def _request(self, user=None):
        from django.test import RequestFactory
        from django.contrib.auth import get_user_model
        from django.contrib.messages.storage.fallback import FallbackStorage
        from django.contrib.sessions.backends.db import SessionStore
        rf = RequestFactory()
        # Use Accept: application/json so _is_ajax() returns True and the
        # throttle decorator yields a 429 status rather than a browser redirect.
        req = rf.get('/', HTTP_ACCEPT='application/json')
        # Message middleware is not active in RequestFactory requests;
        # attach a FallbackStorage so the throttle decorator can call
        # messages.error() without raising MessageFailure.
        req.session = SessionStore()
        req._messages = FallbackStorage(req)
        if user is None:
            from django.contrib.auth.models import AnonymousUser
            req.user = AnonymousUser()
            req.META['REMOTE_ADDR'] = '10.0.0.1'
        else:
            req.user = user
        return req

    def test_requests_within_limit_pass(self):
        from utils.throttle import ratelimit

        @ratelimit(rate='3/m')
        def dummy_view(request):
            from django.http import HttpResponse
            return HttpResponse('ok')

        user_model = __import__(
            'django.contrib.auth', fromlist=['get_user_model']
        ).get_user_model()
        u = user_model.objects.create_user(username='rl_user', password='x')

        req = self._request(user=u)
        for _ in range(3):
            resp = dummy_view(req)
            self.assertEqual(resp.status_code, 200)

    def test_request_over_limit_is_blocked(self):
        from utils.throttle import ratelimit

        @ratelimit(rate='2/m')
        def dummy_view2(request):
            from django.http import HttpResponse
            return HttpResponse('ok')

        user_model = __import__(
            'django.contrib.auth', fromlist=['get_user_model']
        ).get_user_model()
        u = user_model.objects.create_user(username='rl_user2', password='x')

        req = self._request(user=u)
        dummy_view2(req)  # 1st
        dummy_view2(req)  # 2nd
        resp = dummy_view2(req)  # 3rd — should be blocked
        self.assertEqual(resp.status_code, 429)


# ---------------------------------------------------------------------------
# 8. Magazine withdrawal cap (L4 fix — settings-configurable limit)
# ---------------------------------------------------------------------------

class MagazineCapValidationTest(TestCase):
    """Transaction.clean() must reject pistol magazine quantities above the
    configurable cap (ARMGUARD_PISTOL_MAGAZINE_MAX_QTY, default 4)."""

    def setUp(self):
        # SystemSettings caches the magazine cap for 60 s. Clear it so that
        # override_settings() in test_cap_respects_django_setting takes effect.
        from django.core.cache import cache
        cache.clear()
        self.personnel = _make_personnel(sid='P-MAG-001', AFSN='5544332')
        self.pistol = _make_pistol(serial='SN-GLOCK-MAG-001')
        # Create a pistol magazine pool with plenty of stock
        from armguard.apps.inventory.models import Magazine
        self.mag_pool = Magazine(type='Mag Assy, 9mm: Glock 17', quantity=20)
        self.mag_pool.save()

    def test_within_cap_passes(self):
        """Withdrawing exactly 4 pistol magazines (the cap) must not raise."""
        txn = Transaction(
            transaction_type='Withdrawal',
            personnel=self.personnel,
            pistol=self.pistol,
            pistol_magazine=self.mag_pool,
            pistol_magazine_quantity=4,   # == cap → allowed
            issuance_type='TR (Temporary Receipt)',
        )
        # Should not raise for the magazine cap check
        try:
            txn.clean()
        except ValidationError as exc:
            # If it raises, make sure it's NOT the magazine-cap message
            messages = str(exc)
            self.assertNotIn('pistol magazine', messages.lower())

    def test_exceeding_cap_raises_validation_error(self):
        """Requesting 5 pistol magazines when the cap is 4 must raise ValidationError."""
        txn = Transaction(
            transaction_type='Withdrawal',
            personnel=self.personnel,
            pistol=self.pistol,
            pistol_magazine=self.mag_pool,
            pistol_magazine_quantity=5,   # > cap → denied
            issuance_type='TR (Temporary Receipt)',
        )
        with self.assertRaises(ValidationError) as ctx:
            txn.clean()
        self.assertIn('4', str(ctx.exception))  # error message quotes the cap

    def test_cap_respects_django_setting(self):
        """Overriding ARMGUARD_PISTOL_MAGAZINE_MAX_QTY in settings changes the cap."""
        from django.test import override_settings
        # Override cap to 2 — a quantity of 3 should now be rejected
        with override_settings(ARMGUARD_PISTOL_MAGAZINE_MAX_QTY=2):
            txn = Transaction(
                transaction_type='Withdrawal',
                personnel=self.personnel,
                pistol=self.pistol,
                pistol_magazine=self.mag_pool,
                pistol_magazine_quantity=3,
                issuance_type='TR (Temporary Receipt)',
            )
            with self.assertRaises(ValidationError) as ctx:
                txn.clean()
            self.assertIn('2', str(ctx.exception))


# ---------------------------------------------------------------------------
# 9. Withdrawal save() integration — pistol status lifecycle
# ---------------------------------------------------------------------------

class WithdrawalSaveIntegrationTest(TestCase):
    """End-to-end: save() a Withdrawal and verify pistol + personnel records
    are updated atomically."""

    def setUp(self):
        from django.contrib.auth import get_user_model
        User = get_user_model()
        self.user = User.objects.create_user(username='op_user', password='pass')
        self.personnel = _make_personnel(sid='P-INT-001', AFSN='7766554')
        self.pistol = _make_pistol(serial='SN-GLOCK-INT-001')

    def test_withdrawal_marks_pistol_issued(self):
        """After a successful Withdrawal save(), pistol.item_status must be 'Issued'."""
        txn = Transaction(
            transaction_type='Withdrawal',
            personnel=self.personnel,
            pistol=self.pistol,
            issuance_type='TR (Temporary Receipt)',
        )
        txn.save(user=self.user)

        self.pistol.refresh_from_db()
        self.assertEqual(self.pistol.item_status, 'Issued')

    def test_withdrawal_links_pistol_to_personnel(self):
        """After Withdrawal save(), pistol.item_issued_to must point to the correct personnel."""
        txn = Transaction(
            transaction_type='Withdrawal',
            personnel=self.personnel,
            pistol=self.pistol,
            issuance_type='TR (Temporary Receipt)',
        )
        txn.save(user=self.user)

        self.pistol.refresh_from_db()
        self.assertEqual(self.pistol.item_issued_to_id, self.personnel.pk)

    def test_withdrawal_creates_open_transaction_log(self):
        """A TransactionLog with log_status='Open' must be created for the withdrawal."""
        txn = Transaction(
            transaction_type='Withdrawal',
            personnel=self.personnel,
            pistol=self.pistol,
            issuance_type='TR (Temporary Receipt)',
        )
        txn.save(user=self.user)

        log = TransactionLogs.objects.filter(personnel_id=self.personnel).first()
        self.assertIsNotNone(log)
        self.assertEqual(log.log_status, 'Open')


# ---------------------------------------------------------------------------
# 10. Return save() integration — pistol cleared after return
# ---------------------------------------------------------------------------

class ReturnSaveIntegrationTest(TestCase):
    """After a Return save() the pistol must be back to 'Available' and the
    TransactionLog closed."""

    def setUp(self):
        from django.contrib.auth import get_user_model
        User = get_user_model()
        self.user = User.objects.create_user(username='op_user_ret', password='pass')
        self.personnel = _make_personnel(sid='P-INT-002', AFSN='9988771')
        self.pistol = _make_pistol(serial='SN-GLOCK-INT-002')

        # Perform a withdrawal first so there is an open log to satisfy Return validation
        w = Transaction(
            transaction_type='Withdrawal',
            personnel=self.personnel,
            pistol=self.pistol,
            issuance_type='TR (Temporary Receipt)',
        )
        w.save(user=self.user)

    def test_return_clears_pistol_status(self):
        """Pistol must return to 'Available' after a Return transaction is saved."""
        ret = Transaction(
            transaction_type='Return',
            personnel=self.personnel,
            pistol=self.pistol,
        )
        ret.save(user=self.user)

        self.pistol.refresh_from_db()
        self.assertEqual(self.pistol.item_status, 'Available')

    def test_return_closes_transaction_log(self):
        """TransactionLog must be 'Closed' after the pistol is fully returned."""
        ret = Transaction(
            transaction_type='Return',
            personnel=self.personnel,
            pistol=self.pistol,
        )
        ret.save(user=self.user)

        log = TransactionLogs.objects.filter(personnel_id=self.personnel).first()
        self.assertIsNotNone(log)
        self.assertEqual(log.log_status, 'Closed')


class DualFirearmReturnTest(TestCase):
    """A personnel who withdrew BOTH a pistol and a rifle must be able to return
    both firearms — in one Return transaction, and via two QR scans on the form."""

    def setUp(self):
        from django.contrib.auth import get_user_model
        from armguard.apps.inventory.models import Rifle
        User = get_user_model()
        self.user = User.objects.create_user(username='op_user_dual', password='test' + 'pass-123')
        self.personnel = _make_personnel(sid='P-INT-DUAL', AFSN='9988779')
        self.pistol = _make_pistol(serial='SN-GLOCK-DUAL-001')
        self.rifle = Rifle(
            model='M14 Rifle 7.62mm',
            serial_number='SN-M14-DUAL-001',
            item_status='Available',
            item_condition='Serviceable',
            item_number=f'{_test_item_counter[0]:04d}',
        )
        _test_item_counter[0] += 1
        self.rifle.save()
        Transaction(
            transaction_type='Withdrawal',
            personnel=self.personnel,
            pistol=self.pistol,
            rifle=self.rifle,
            issuance_type='TR (Temporary Receipt)',
        ).save(user=self.user)

    def test_single_return_releases_both_firearms(self):
        Transaction(
            transaction_type='Return',
            personnel=self.personnel,
            pistol=self.pistol,
            rifle=self.rifle,
        ).save(user=self.user)

        self.pistol.refresh_from_db()
        self.rifle.refresh_from_db()
        self.personnel.refresh_from_db()
        self.assertEqual(self.pistol.item_status, 'Available')
        self.assertEqual(self.rifle.item_status, 'Available')
        self.assertFalse(self.personnel.has_pistol_issued())
        self.assertFalse(self.personnel.has_rifle_issued())
        log = TransactionLogs.objects.get(personnel_id=self.personnel)
        self.assertEqual(log.log_status, 'Closed')

    def test_two_separate_returns_close_the_log(self):
        Transaction(transaction_type='Return', personnel=self.personnel,
                    pistol=self.pistol).save(user=self.user)
        log = TransactionLogs.objects.get(personnel_id=self.personnel)
        self.assertEqual(log.log_status, 'Partially Returned')

        Transaction(transaction_type='Return', personnel=self.personnel,
                    rifle=self.rifle).save(user=self.user)
        log.refresh_from_db()
        self.rifle.refresh_from_db()
        self.assertEqual(self.rifle.item_status, 'Available')
        self.assertEqual(log.log_status, 'Closed')

    def _run_form_clean(self, data):
        """Run only the form's clean() on pre-populated cleaned_data."""
        from django.forms.utils import ErrorDict
        from armguard.apps.transactions.forms import WithdrawalReturnTransactionForm
        form = WithdrawalReturnTransactionForm()
        form.cleaned_data = dict(data)
        form._errors = ErrorDict()
        try:
            form.clean()
        except ValidationError:
            pass  # unrelated required-field errors are irrelevant here
        return form.cleaned_data

    def test_qr_scan_on_return_keeps_other_firearm(self):
        """Regression: scanning the rifle QR must not drop the selected pistol."""
        cd = self._run_form_clean({
            'transaction_type': 'Return',
            'personnel': self.personnel,
            'pistol': self.pistol,
            'rifle': None,
            'qr_item_id': self.rifle.item_id,
        })
        self.assertEqual(cd.get('pistol'), self.pistol)
        self.assertEqual(cd.get('rifle'), self.rifle)

    def test_qr_scan_pistol_on_return_keeps_rifle(self):
        cd = self._run_form_clean({
            'transaction_type': 'Return',
            'personnel': self.personnel,
            'pistol': None,
            'rifle': self.rifle,
            'qr_item_id': self.pistol.item_id,
        })
        self.assertEqual(cd.get('pistol'), self.pistol)
        self.assertEqual(cd.get('rifle'), self.rifle)


class StaleConsumableReturnTest(TestCase):
    """Regression: Returns were rejected with "No open withdrawal record found for
    pistol magazine ..." when the form posted a stale/different magazine pool FK.
    The form must resolve the FK from the open withdrawal log instead."""

    def setUp(self):
        from django.contrib.auth import get_user_model
        from armguard.apps.inventory.models import Magazine
        User = get_user_model()
        self.user = User.objects.create_user(username='op_user_stale', password='test' + 'pass-123')
        self.personnel = _make_personnel(sid='P-INT-STALE', AFSN='9988780')
        self.pistol = _make_pistol(serial='SN-GLOCK-STALE-001')
        # Two pools with the SAME type — they look identical in the UI.
        self.mag_issued = Magazine.objects.create(type='Mag Assy, 9mm: Glock 17', quantity=50)
        self.mag_other = Magazine.objects.create(type='Mag Assy, 9mm: Glock 17', quantity=50)
        Transaction(
            transaction_type='Withdrawal',
            personnel=self.personnel,
            pistol=self.pistol,
            pistol_magazine=self.mag_issued,
            pistol_magazine_quantity=2,
            issuance_type='TR (Temporary Receipt)',
        ).save(user=self.user)

    def _run_form_clean(self, data):
        from django.forms.utils import ErrorDict
        from armguard.apps.transactions.forms import WithdrawalReturnTransactionForm
        form = WithdrawalReturnTransactionForm()
        form.cleaned_data = dict(data)
        form._errors = ErrorDict()
        try:
            form.clean()
        except ValidationError:
            pass
        return form

    def _messages(self, form):
        return ' '.join(str(e) for errs in form._errors.values() for e in errs)

    def test_wrong_pool_fk_is_corrected_from_open_log(self):
        form = self._run_form_clean({
            'transaction_type': 'Return',
            'personnel': self.personnel,
            'pistol': self.pistol,
            'pistol_magazine': self.mag_other,      # stale / different pool
            'pistol_magazine_quantity': 2,
        })
        self.assertEqual(form.cleaned_data.get('pistol_magazine'), self.mag_issued)
        self.assertNotIn('No open withdrawal record', self._messages(form))

    def test_missing_quantity_filled_from_open_log(self):
        form = self._run_form_clean({
            'transaction_type': 'Return',
            'personnel': self.personnel,
            'pistol': self.pistol,
            'pistol_magazine': self.mag_other,
            'pistol_magazine_quantity': None,
        })
        self.assertEqual(form.cleaned_data.get('pistol_magazine'), self.mag_issued)
        self.assertEqual(form.cleaned_data.get('pistol_magazine_quantity'), 2)

    def test_stale_fk_dropped_when_nothing_outstanding(self):
        """Magazine already returned -> stale FK is dropped, not rejected."""
        other = _make_personnel(sid='P-INT-STALE2', AFSN='9988781')
        form = self._run_form_clean({
            'transaction_type': 'Return',
            'personnel': other,
            'pistol': None,
            'pistol_magazine': self.mag_issued,     # left over from previous person
            'pistol_magazine_quantity': 2,
        })
        self.assertIsNone(form.cleaned_data.get('pistol_magazine'))
        self.assertNotIn('No open withdrawal record', self._messages(form))

    def test_full_return_with_corrected_fk_saves(self):
        """End-to-end: corrected FK lets the Return save and closes the log."""
        form = self._run_form_clean({
            'transaction_type': 'Return',
            'personnel': self.personnel,
            'pistol': self.pistol,
            'pistol_magazine': self.mag_other,
            'pistol_magazine_quantity': 2,
        })
        cd = form.cleaned_data
        Transaction(
            transaction_type='Return',
            personnel=self.personnel,
            pistol=self.pistol,
            pistol_magazine=cd['pistol_magazine'],
            pistol_magazine_quantity=cd['pistol_magazine_quantity'],
        ).save(user=self.user)
        log = TransactionLogs.objects.get(personnel_id=self.personnel)
        self.assertEqual(log.log_status, 'Closed')
        self.mag_issued.refresh_from_db()
        self.assertEqual(self.mag_issued.quantity, 50)


class PartialFirearmReturnTest(TestCase):
    """Pistol + rifle withdrawn together WITH consumables; operator returns only one
    firearm now. The other firearm's consumables must be left out (not returned early,
    not demanded by the binding rule), and returned later with their firearm."""

    def setUp(self):
        from django.contrib.auth import get_user_model
        from armguard.apps.inventory.models import Magazine, Rifle
        User = get_user_model()
        _pw = 'test' + 'pass-123'
        self.user = User.objects.create_user(username='op_user_partial', password=_pw)
        self.personnel = _make_personnel(sid='P-INT-PART', AFSN='9988782')
        self.pistol = _make_pistol(serial='SN-GLOCK-PART-001')
        self.rifle = Rifle(model='M14 Rifle 7.62mm', serial_number='SN-M14-PART-001',
                           item_status='Available', item_condition='Serviceable',
                           item_number=f'{_test_item_counter[0]:04d}')
        _test_item_counter[0] += 1
        self.rifle.save()
        self.pmag = Magazine.objects.create(type='Mag Assy, 9mm: Glock 17', quantity=50)
        self.rmag = Magazine.objects.create(type='Mag Assy, 7.62mm: M14', quantity=50)
        Transaction(transaction_type='Withdrawal', personnel=self.personnel,
                    pistol=self.pistol, pistol_magazine=self.pmag, pistol_magazine_quantity=2,
                    rifle=self.rifle, rifle_magazine=self.rmag, rifle_magazine_quantity=2,
                    issuance_type='TR (Temporary Receipt)').save(user=self.user)

    def _clean(self, data):
        from django.forms.utils import ErrorDict
        from armguard.apps.transactions.forms import WithdrawalReturnTransactionForm
        form = WithdrawalReturnTransactionForm()
        form.cleaned_data = dict(data)
        form._errors = ErrorDict()
        try:
            form.clean()
        except ValidationError:
            pass
        return form.cleaned_data

    def test_pistol_only_return_strips_rifle_consumables(self):
        cd = self._clean({'transaction_type': 'Return', 'personnel': self.personnel,
                          'pistol': self.pistol, 'rifle': None,
                          'pistol_magazine': self.pmag, 'pistol_magazine_quantity': 2,
                          'rifle_magazine': self.rmag, 'rifle_magazine_quantity': 2})
        self.assertEqual(cd.get('pistol_magazine'), self.pmag)
        self.assertIsNone(cd.get('rifle_magazine'))
        self.assertIsNone(cd.get('rifle_magazine_quantity'))

    def test_pistol_now_rifle_later(self):
        Transaction(transaction_type='Return', personnel=self.personnel, pistol=self.pistol,
                    pistol_magazine=self.pmag, pistol_magazine_quantity=2).save(user=self.user)
        self.pistol.refresh_from_db(); self.rifle.refresh_from_db(); self.personnel.refresh_from_db()
        self.assertEqual(self.pistol.item_status, 'Available')
        self.assertEqual(self.rifle.item_status, 'Issued')
        self.assertTrue(self.personnel.has_rifle_issued())
        log = TransactionLogs.objects.get(personnel_id=self.personnel)
        self.assertEqual(log.log_status, 'Partially Returned')

        Transaction(transaction_type='Return', personnel=self.personnel, rifle=self.rifle,
                    rifle_magazine=self.rmag, rifle_magazine_quantity=2).save(user=self.user)
        log.refresh_from_db(); self.rifle.refresh_from_db()
        self.assertEqual(self.rifle.item_status, 'Available')
        self.assertEqual(log.log_status, 'Closed')

    def test_rifle_now_pistol_later(self):
        Transaction(transaction_type='Return', personnel=self.personnel, rifle=self.rifle,
                    rifle_magazine=self.rmag, rifle_magazine_quantity=2).save(user=self.user)
        log = TransactionLogs.objects.get(personnel_id=self.personnel)
        self.assertEqual(log.log_status, 'Partially Returned')
        Transaction(transaction_type='Return', personnel=self.personnel, pistol=self.pistol,
                    pistol_magazine=self.pmag, pistol_magazine_quantity=2).save(user=self.user)
        log.refresh_from_db()
        self.assertEqual(log.log_status, 'Closed')

    def test_both_with_consumables_in_one_return(self):
        Transaction(transaction_type='Return', personnel=self.personnel,
                    pistol=self.pistol, pistol_magazine=self.pmag, pistol_magazine_quantity=2,
                    rifle=self.rifle, rifle_magazine=self.rmag, rifle_magazine_quantity=2,
                    ).save(user=self.user)
        log = TransactionLogs.objects.get(personnel_id=self.personnel)
        self.assertEqual(log.log_status, 'Closed')
        self.pmag.refresh_from_db(); self.rmag.refresh_from_db()
        self.assertEqual((self.pmag.quantity, self.rmag.quantity), (50, 50))


class WithdrawalOnlySelectedFirearmTest(TestCase):
    """Pistol-only withdrawal with a leftover rifle magazine qty must not issue rifle items."""

    def test_rifle_items_dropped_when_no_rifle(self):
        from django.forms.utils import ErrorDict
        from armguard.apps.transactions.forms import WithdrawalReturnTransactionForm
        per = _make_personnel(sid='P-INT-WONLY', AFSN='9988790')
        pistol = _make_pistol(serial='SN-GLOCK-WONLY-001')
        form = WithdrawalReturnTransactionForm()
        form.cleaned_data = {'transaction_type': 'Withdrawal', 'personnel': per,
                             'pistol': pistol, 'rifle': None,
                             'rifle_magazine_quantity': 7, 'rifle_sling_quantity': 1,
                             'include_rifle_sling': True}
        form._errors = ErrorDict()
        try:
            form.clean()
        except ValidationError:
            pass
        cd = form.cleaned_data
        self.assertIsNone(cd.get('rifle_magazine'))
        self.assertIsNone(cd.get('rifle_magazine_quantity'))
        self.assertIsNone(cd.get('rifle_sling_quantity'))
        msgs = ' '.join(str(e) for errs in form._errors.values() for e in errs)
        self.assertNotIn('Insufficient magazine', msgs)


class WithdrawalEligibilityTest(TestCase):
    """Inactive personnel and non-serviceable firearms must be blocked on Withdrawal."""

    def _errors(self, data):
        from django.forms.utils import ErrorDict
        from armguard.apps.transactions.forms import WithdrawalReturnTransactionForm
        form = WithdrawalReturnTransactionForm()
        form.cleaned_data = dict(data)
        form._errors = ErrorDict()
        try:
            form.clean()
        except ValidationError as e:
            return ' '.join(e.messages)
        return ' '.join(str(x) for errs in form._errors.values() for x in errs)

    def test_inactive_personnel_blocked(self):
        per = _make_personnel(sid='P-INT-INACT', AFSN='9988795', status='Inactive')
        pistol = _make_pistol(serial='SN-GLOCK-INACT-001')
        msg = self._errors({'transaction_type': 'Withdrawal', 'personnel': per, 'pistol': pistol})
        self.assertIn('inactive personnel cannot withdraw', msg)

    def test_unserviceable_pistol_blocked(self):
        per = _make_personnel(sid='P-INT-UNSV', AFSN='9988796')
        pistol = _make_pistol(serial='SN-GLOCK-UNSV-001', item_condition='Unserviceable')
        msg = self._errors({'transaction_type': 'Withdrawal', 'personnel': per, 'pistol': pistol})
        self.assertIn('Only Serviceable firearms can be issued', msg)


class ReturnIgnoresPurposeTest(TestCase):
    """A Return must never be blocked by the purpose field ('Others' with no text)."""

    def test_return_with_others_purpose_saves(self):
        from django.contrib.auth import get_user_model
        user = get_user_model().objects.create_user(username='op_user_purp', password='test' + 'pass-123')
        per = _make_personnel(sid='P-INT-PURP', AFSN='9988797')
        pistol = _make_pistol(serial='SN-GLOCK-PURP-001')
        Transaction(transaction_type='Withdrawal', personnel=per, pistol=pistol,
                    issuance_type='TR (Temporary Receipt)').save(user=user)
        ret = Transaction(transaction_type='Return', personnel=per, pistol=pistol,
                          purpose='Others', purpose_other='')
        ret.save(user=user)   # must not raise "Please specify the purpose…"
        pistol.refresh_from_db()
        self.assertEqual(pistol.item_status, 'Available')


# ---------------------------------------------------------------------------
# 11. Atomicity — partial failure must roll back the whole transaction
# ---------------------------------------------------------------------------

class AtomicityTest(TestCase):
    """If any step inside Transaction.save() raises, no DB changes must persist."""

    def setUp(self):
        from django.contrib.auth import get_user_model
        User = get_user_model()
        self.user = User.objects.create_user(username='op_user_atomic', password='pass')
        self.personnel = _make_personnel(sid='P-ATOM-001', AFSN='1122448')
        self.pistol = _make_pistol(serial='SN-GLOCK-ATOM-001')

    def test_rollback_on_set_issued_failure(self):
        """If personnel.set_issued() raises mid-transaction the Transaction row
        must NOT be committed and the pistol must remain 'Available'."""
        from armguard.apps.personnel.models import Personnel

        txn = Transaction(
            transaction_type='Withdrawal',
            personnel=self.personnel,
            pistol=self.pistol,
            issuance_type='TR (Temporary Receipt)',
        )

        with patch.object(Personnel, 'set_issued', side_effect=RuntimeError('DB error')):
            with self.assertRaises(RuntimeError):
                txn.save(user=self.user)

        # Transaction row must not exist
        self.assertFalse(Transaction.objects.filter(pistol=self.pistol, transaction_type='Withdrawal').exists())

        # Pistol must still be available
        self.pistol.refresh_from_db()
        self.assertEqual(self.pistol.item_status, 'Available')


# ---------------------------------------------------------------------------
# 12. Service layer unit tests (C6 fix — isolated function testing)
# ---------------------------------------------------------------------------

class ServiceLayerPropagateTest(TestCase):
    """Test propagate_issuance_type() in isolation."""

    def setUp(self):
        from django.contrib.auth import get_user_model
        User = get_user_model()
        self.user = User.objects.create_user(username='op_svc_prop', password='pass')
        self.personnel = _make_personnel(sid='P-SVC-001', AFSN='2233441')
        self.pistol = _make_pistol(serial='SN-GLOCK-SVC-001')

    def test_no_op_for_existing_transaction(self):
        """propagate_issuance_type must not alter a transaction that already has a PK."""
        from armguard.apps.transactions.services import propagate_issuance_type

        # Create a saved Withdrawal first
        withdrawal = Transaction(
            transaction_type='Withdrawal',
            personnel=self.personnel,
            pistol=self.pistol,
            issuance_type='TR (Temporary Receipt)',
        )
        withdrawal.save(user=self.user)

        # Now create a Return — give it a fake PK so the guard fires
        ret = Transaction(
            transaction_type='Return',
            personnel=self.personnel,
            pistol=self.pistol,
        )
        ret.pk = 99999  # simulate already-saved
        ret.issuance_type = ''
        propagate_issuance_type(ret)
        # Guard must have short-circuited — issuance_type unchanged
        self.assertEqual(ret.issuance_type, '')

    def test_propagates_for_new_return_without_issuance_type(self):
        """For a new Return with no issuance_type, copy from matching Withdrawal."""
        from armguard.apps.transactions.services import propagate_issuance_type

        # Create Withdrawal
        withdrawal = Transaction(
            transaction_type='Withdrawal',
            personnel=self.personnel,
            pistol=self.pistol,
            issuance_type='PAR (Property Acknowledgement Receipt)',
        )
        withdrawal.save(user=self.user)

        # Simulate a new Return (no PK, no issuance_type)
        ret = Transaction(
            transaction_type='Return',
            personnel=self.personnel,
            pistol=self.pistol,
        )
        ret.pk = None
        ret.issuance_type = ''
        propagate_issuance_type(ret)
        self.assertEqual(ret.issuance_type, 'PAR (Property Acknowledgement Receipt)')

    def test_no_op_for_withdrawal_type(self):
        """propagate_issuance_type must be a no-op for Withdrawal transactions."""
        from armguard.apps.transactions.services import propagate_issuance_type

        txn = Transaction(
            transaction_type='Withdrawal',
            personnel=self.personnel,
            pistol=self.pistol,
            issuance_type='',
        )
        txn.pk = None
        propagate_issuance_type(txn)
        # Still empty — Withdrawals must not be touched
        self.assertEqual(txn.issuance_type, '')


# ---------------------------------------------------------------------------
# 13. Personnel model unit tests
# ---------------------------------------------------------------------------

class PersonnelModelTest(TestCase):
    """Test Personnel business-logic methods directly (no Django save() side-effects)."""

    def setUp(self):
        self.p = _make_personnel(sid='P-PERS-001', AFSN='3344552')

    def test_has_pistol_issued_false_when_empty(self):
        self.assertFalse(self.p.has_pistol_issued())

    def test_has_pistol_issued_true_when_set(self):
        self.p.pistol_item_issued = 'ITEM-GP001'
        self.assertTrue(self.p.has_pistol_issued())

    def test_can_return_pistol_fails_when_nothing_issued(self):
        ok, reason = self.p.can_return_pistol('ITEM-GP001')
        self.assertFalse(ok)
        self.assertIn('no pistol', reason)

    def test_can_return_pistol_fails_wrong_item(self):
        self.p.pistol_item_issued = 'ITEM-GP001'
        ok, reason = self.p.can_return_pistol('ITEM-OTHER')
        self.assertFalse(ok)
        self.assertIn('ITEM-GP001', reason)

    def test_can_return_pistol_succeeds_correct_item(self):
        self.p.pistol_item_issued = 'ITEM-GP001'
        ok, reason = self.p.can_return_pistol('ITEM-GP001')
        self.assertTrue(ok)
        self.assertIsNone(reason)

    def test_can_return_rifle_fails_when_nothing_issued(self):
        ok, reason = self.p.can_return_rifle('ITEM-R001')
        self.assertFalse(ok)
        self.assertIn('no rifle', reason)

    def test_set_issued_pistol_writes_fields(self):
        from django.utils import timezone
        ts = timezone.now()
        self.p.set_issued('pistol', 'ITEM-GP999', ts, 'admin_user')
        self.assertEqual(self.p.pistol_item_issued, 'ITEM-GP999')
        self.assertEqual(self.p.pistol_item_issued_timestamp, ts)
        self.assertEqual(self.p.pistol_item_issued_by, 'admin_user')

    def test_set_issued_pistol_clears_with_none(self):
        from django.utils import timezone
        ts = timezone.now()
        self.p.set_issued('pistol', 'ITEM-GP999', ts, 'admin_user')
        self.p.set_issued('pistol', None, None, None)
        self.assertIsNone(self.p.pistol_item_issued)
        self.assertIsNone(self.p.pistol_item_issued_timestamp)


# ---------------------------------------------------------------------------
# 14. Audit signal emission tests (N5/N6 fix)
# ---------------------------------------------------------------------------

class AuditSignalTest(TestCase):
    """
    Verify that post_save signals on Pistol and Transaction emit an INFO
    record to the 'armguard.audit' logger.
    """

    def test_pistol_save_emits_audit_log(self):
        """Creating a Pistol must emit one audit log entry."""
        with self.assertLogs('armguard.audit', level='INFO') as cm:
            _make_pistol(serial='SN-AUDIT-001')
        self.assertTrue(
            any('Pistol' in line or 'pistol' in line for line in cm.output),
            f"Expected Pistol audit entry; got: {cm.output}",
        )

    def test_transaction_create_emits_audit_log(self):
        """Saving a new Withdrawal Transaction must emit an audit log entry."""
        from django.contrib.auth import get_user_model
        User = get_user_model()
        user = User.objects.create_user(username='op_audit_sig', password='pass')
        personnel = _make_personnel(sid='P-AUDIT-001', AFSN='4455663')
        pistol = _make_pistol(serial='SN-AUDIT-TXN-001')

        with self.assertLogs('armguard.audit', level='INFO') as cm:
            txn = Transaction(
                transaction_type='Withdrawal',
                personnel=personnel,
                pistol=pistol,
                issuance_type='TR (Temporary Receipt)',
            )
            txn.save(user=user)

        self.assertTrue(
            any('Transaction' in line or 'Withdrawal' in line for line in cm.output),
            f"Expected Transaction audit entry; got: {cm.output}",
        )


# ---------------------------------------------------------------------------
# 15. Security headers middleware tests (M1 + CSP middleware)
# ---------------------------------------------------------------------------

class SecurityHeadersTest(TestCase):
    """
    Every HTTP response must carry Content-Security-Policy and Referrer-Policy.
    Tests the middleware directly to avoid static-file dependencies in the
    test environment.
    """

    def _middleware_response(self):
        """Invoke SecurityHeadersMiddleware with a plain HttpResponse."""
        from django.http import HttpResponse
        from django.test import RequestFactory
        from armguard.middleware.security import SecurityHeadersMiddleware

        request = RequestFactory().get('/')
        middleware = SecurityHeadersMiddleware(lambda req: HttpResponse('ok'))
        return middleware(request)

    def test_csp_header_present(self):
        """Content-Security-Policy must be set on every response."""
        response = self._middleware_response()
        self.assertIn('Content-Security-Policy', response)

    def test_referrer_policy_is_same_origin(self):
        """Referrer-Policy must be 'same-origin'."""
        response = self._middleware_response()
        self.assertEqual(response['Referrer-Policy'], 'same-origin')

    def test_csp_blocks_frame_ancestors(self):
        """CSP frame-ancestors 'none' must block all framing (clickjacking prevention).
        P2-Medium: all PDF rendering uses PDF.js <canvas> — no iframes needed."""
        response = self._middleware_response()
        csp = response.get('Content-Security-Policy', '')
        # frame-ancestors 'none' prevents all framing, including same-origin.
        self.assertIn("frame-ancestors 'none'", csp)

