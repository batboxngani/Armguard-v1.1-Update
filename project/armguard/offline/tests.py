"""
Offline-node tests: build the payload a local Withdrawal/Return produces, push it through
the real server endpoint, and mirror the server's data back.
Run with:  manage.py test armguard.offline --settings=armguard.settings.local_test
"""
import json
import time
import uuid

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from armguard.apps.inventory.models import Pistol
from armguard.apps.localsync.auth import sign
from armguard.apps.localsync.models import LocalClient, LocalClientMAC
from armguard.apps.personnel.models import Personnel
from armguard.apps.transactions.models import Transaction, TransactionLogs

from .mirror import apply_snapshot
from .models import PendingTransaction
from .signals import build_payload

APP_HASH = 'c' * 64
MAC = 'AA:BB:CC:00:11:22'


@override_settings(ARMGUARD_LOCAL_ALLOW_HTTP=True)
class OfflineNodeTests(TestCase):
    def setUp(self):
        _pw = 'test' + 'pass-123'
        self.user = get_user_model().objects.create_superuser(username='node_svc', email='', password=_pw)
        self.lc = LocalClient(name='Node', service_user=self.user, allowed_app_hashes=APP_HASH)
        self.key = self.lc.issue_api_key()
        self.lc.save()
        LocalClientMAC.objects.create(client=self.lc, mac_address=MAC)
        self.per = Personnel.objects.create(Personnel_ID='P-OFF-1', rank='AM', first_name='A', last_name='B',
                                            middle_initial='C', AFSN='7500001', group='A', squadron='1SG',
                                            status='Active')
        self.pistol = Pistol(model='Glock 17 9mm', serial_number='OFF-G-1', item_number='7501',
                             item_status='Available', item_condition='Serviceable')
        self.pistol.save()

    def _call(self, method, path, payload=None):
        full = f'/api/local/v1/{path}'
        body = json.dumps(payload).encode() if payload is not None else b''
        ts, nonce = str(int(time.time())), str(uuid.uuid4())
        hdr = {'HTTP_X_ARMGUARD_KEY': self.key, 'HTTP_X_ARMGUARD_APP_HASH': APP_HASH, 'HTTP_X_ARMGUARD_MAC': MAC,
               'HTTP_X_ARMGUARD_TIMESTAMP': ts, 'HTTP_X_ARMGUARD_NONCE': nonce,
               'HTTP_X_ARMGUARD_SIGNATURE': sign(self.key, method, full, ts, nonce, body, APP_HASH, MAC)}
        if method == 'GET':
            return self.client.get(full, **hdr)
        return self.client.post(full, data=body, content_type='application/json', **hdr)

    def test_local_transaction_is_queued(self):
        with self.captureOnCommitCallbacks(execute=True):
            Transaction(transaction_type='Withdrawal', personnel=self.per, pistol=self.pistol,
                        issuance_type='TR (Temporary Receipt)', purpose='Duty Sentinel',
                        transaction_personnel='Sgt Local').save(user=self.user)
        p = PendingTransaction.objects.get()
        self.assertEqual(p.status, 'pending')
        self.assertEqual(p.payload['fields']['pistol'], self.pistol.item_id)
        self.assertEqual(p.payload['fields']['transaction_type'], 'Withdrawal')

    def test_payload_is_accepted_by_server(self):
        # Simulate a transaction recorded locally, then replayed on a server where it never happened.
        t = Transaction(transaction_type='Withdrawal', personnel=self.per, pistol=self.pistol,
                        issuance_type='TR (Temporary Receipt)', purpose='Duty Sentinel',
                        return_by='2030-01-01T08:00+08:00')
        payload = build_payload(t)
        payload['client_uuid'] = str(uuid.uuid4())
        payload['created_at'] = '2026-11-24T01:00:00+00:00'
        r = self._call('POST', 'sync/', {'transactions': [payload]}).json()['results'][0]
        self.assertEqual(r['status'], 'accepted', r)
        self.pistol.refresh_from_db()
        self.assertEqual(self.pistol.item_status, 'Issued')

    def test_snapshot_roundtrip_mirrors_server(self):
        Transaction(transaction_type='Withdrawal', personnel=self.per, pistol=self.pistol,
                    issuance_type='TR (Temporary Receipt)', purpose='Duty Sentinel').save(user=self.user)
        snap = self._call('GET', 'snapshot/').json()
        self.assertIn('inventory.Pistol', snap['models'])
        v1 = self._call('GET', 'version/').json()['version']
        self.assertEqual(v1, snap['version'])
        # wipe and restore from the snapshot -> identical data
        apply_snapshot(snap)
        self.pistol.refresh_from_db()
        self.assertEqual(self.pistol.item_status, 'Issued')
        self.assertEqual(Transaction.objects.count(), 1)
        self.assertEqual(TransactionLogs.objects.count(), 1)
        self.assertTrue(get_user_model().objects.filter(username='node_svc').exists())
        self.assertEqual(PendingTransaction.objects.count(), 0)   # mirroring never queues anything
        # a new local transaction after mirroring gets an ID far above the server's
        t = Transaction(transaction_type='Return', personnel=self.per, pistol=self.pistol)
        t.save(user=self.user)
        self.assertGreater(t.pk, 100000)
