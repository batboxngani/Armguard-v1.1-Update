"""
H4 FIX: Test coverage for the dashboard app.

Covers:
  - DashboardView authentication guard
  - View returns 200 with expected context keys for authenticated users

Run with:
    python manage.py test armguard.apps.dashboard
"""
from django.test import TestCase, Client
from django.urls import reverse
from django.contrib.auth import get_user_model

User = get_user_model()


def _login_with_otp(client, user):
    """Log the user in and mark the session as OTP-verified."""
    client.force_login(user)
    session = client.session
    session['_otp_step_done'] = True
    session.save()


class TestDashboardView(TestCase):
    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(username='dashuser', password='TestPass123!')

    def test_anonymous_redirects_to_login(self):
        resp = self.client.get(reverse('dashboard'))
        self.assertIn(resp.status_code, (301, 302))

    def test_authenticated_returns_200(self):
        _login_with_otp(self.client, self.user)
        resp = self.client.get(reverse('dashboard'))
        self.assertEqual(resp.status_code, 200)

    def test_context_has_personnel_stats(self):
        _login_with_otp(self.client, self.user)
        resp = self.client.get(reverse('dashboard'))
        self.assertIn('total_pistols', resp.context)
        self.assertIn('total_rifles', resp.context)

    def test_context_has_recent_transactions(self):
        _login_with_otp(self.client, self.user)
        resp = self.client.get(reverse('dashboard'))
        self.assertIn('total_transactions', resp.context)
        self.assertIn('inventory_rows', resp.context)



class ExactCardCountsTest(TestCase):
    """Dashboard stat cards must show exact counts that add up."""

    def test_counts_match_inventory_and_transactions(self):
        from django.contrib.auth import get_user_model
        from armguard.apps.inventory.models import Pistol, Rifle
        from armguard.apps.personnel.models import Personnel
        from armguard.apps.transactions.models import Transaction
        from armguard.apps.dashboard.views import _card_stats

        user = get_user_model().objects.create_user(username='dash_exact', password='test' + 'pass-123')
        per = Personnel.objects.create(Personnel_ID='P-DASH-1', rank='AM', first_name='A', last_name='B',
                                       middle_initial='C', AFSN='7700001', group='A', squadron='1SG', status='Active')
        pistols = []
        for i in range(2):
            p = Pistol(model='Glock 17 9mm', serial_number=f'DASH-G-{i}', item_number=f'77{i:02d}',
                       item_status='Available', item_condition='Serviceable'); p.save(); pistols.append(p)
        r = Rifle(model='M14 Rifle 7.62mm', serial_number='DASH-R-0', item_number='7700',
                  item_status='Available', item_condition='Serviceable'); r.save()

        Transaction(transaction_type='Withdrawal', personnel=per, pistol=pistols[0], rifle=r,
                    issuance_type='TR (Temporary Receipt)').save(user=user)

        s = _card_stats()
        self.assertEqual(s['total_firearms'], 3)
        self.assertEqual((s['pistols_available'], s['pistols_issued']), (1, 1))
        self.assertEqual((s['rifles_available'], s['rifles_issued']), (0, 1))
        self.assertEqual(s['total_issued'], 2)
        self.assertEqual(s['issued_TR'] + s['issued_PAR'] + s['issued_unknown'], s['total_issued'])
        self.assertEqual(s['issued_TR'], 2)
        self.assertEqual(s['withdrawals_today'], 1)
        self.assertEqual(s['firearms_withdrawn_today'], 2)

        Transaction(transaction_type='Return', personnel=per, pistol=pistols[0]).save(user=user)
        s = _card_stats()
        self.assertEqual((s['pistols_issued'], s['rifles_issued'], s['total_issued']), (0, 1, 1))
        self.assertEqual(s['firearms_returned_today'], 1)



class AnalyticsTablesAddUpTest(TestCase):
    """Each analytics row must satisfy: possessed == on_stock + issued, issued == PAR + TR."""

    def test_rows_add_up(self):
        from django.contrib.auth import get_user_model
        from armguard.apps.inventory.models import Pistol, Magazine
        from armguard.apps.personnel.models import Personnel
        from armguard.apps.transactions.models import Transaction
        from armguard.apps.dashboard import views as dv

        user = get_user_model().objects.create_user(username='dash_tbl', password='test' + 'pass-123')
        per = Personnel.objects.create(Personnel_ID='P-DASH-T', rank='AM', first_name='A', last_name='B',
                                       middle_initial='C', AFSN='7700009', group='A', squadron='1SG', status='Active')
        p = Pistol(model='Glock 17 9mm', serial_number='DASH-T-0', item_number='7790',
                   item_status='Available', item_condition='Serviceable'); p.save()
        mag = Magazine.objects.create(type='Mag Assy, 9mm: Glock 17', quantity=20)
        Transaction(transaction_type='Withdrawal', personnel=per, pistol=p, pistol_magazine=mag,
                    pistol_magazine_quantity=3, issuance_type='TR (Temporary Receipt)').save(user=user)

        inv, _ = dv._build_inventory_table()
        g = next(r for r in inv if r['model'] == 'Glock 17 9mm')
        self.assertEqual((g['possessed'], g['on_stock'], g['issued'], g['issued_tr']), (1, 0, 1, 1))
        for r in inv:
            self.assertEqual(r['possessed'], r['on_stock'] + r['issued'])

        mags, mt = dv._build_magazine_table()
        m = next(r for r in mags if r['nomenclature'] == 'Mag Assy, 9mm: Glock 17')
        self.assertEqual((m['possessed'], m['on_stock'], m['issued'], m['issued_tr']), (20, 17, 3, 3))
        self.assertEqual(mt['possessed'], mt['on_stock'] + mt['issued'])
        for r in mags:
            self.assertEqual(r['issued'], r['issued_par'] + r['issued_tr'])
