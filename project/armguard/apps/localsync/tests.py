import json
import time
import uuid

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from armguard.apps.inventory.models import Pistol
from armguard.apps.personnel.models import Personnel
from armguard.apps.transactions.models import Transaction

from .auth import sign
from .models import LocalAccessLog, LocalClient, LocalClientMAC, SyncedTransaction

APP_HASH = 'a' * 64
MAC = 'AA:BB:CC:DD:EE:01'


@override_settings(ARMGUARD_LOCAL_ALLOW_HTTP=True)
class LocalSyncTests(TestCase):
    def setUp(self):
        U = get_user_model()
        self.user = U.objects.create_superuser(username='local_svc', password='test' + 'pass-123', email='')
        self.client_obj = LocalClient(name='PC1', service_user=self.user, allowed_app_hashes=APP_HASH)
        self.key = self.client_obj.issue_api_key()
        self.client_obj.save()
        LocalClientMAC.objects.create(client=self.client_obj, mac_address='aa-bb-cc-dd-ee-01')
        self.per = Personnel.objects.create(Personnel_ID='P-LS-1', rank='AM', first_name='A', last_name='B',
                                            middle_initial='C', AFSN='7600001', group='A', squadron='1SG',
                                            status='Active')
        self.pistol = Pistol(model='Glock 17 9mm', serial_number='LS-G-1', item_number='7601',
                             item_status='Available', item_condition='Serviceable')
        self.pistol.save()

    def call(self, method, path, payload=None, key=None, app_hash=APP_HASH, mac=MAC, ts=None, nonce=None, tamper=False):
        key = key or self.key
        full = f'/api/local/v1/{path}'
        body = json.dumps(payload).encode() if payload is not None else b''
        ts = str(ts or int(time.time()))
        nonce = nonce or str(uuid.uuid4())
        sig = sign(key, method, full, ts, nonce, body, app_hash, mac)
        hdr = {'HTTP_X_ARMGUARD_KEY': key, 'HTTP_X_ARMGUARD_APP_HASH': app_hash, 'HTTP_X_ARMGUARD_MAC': mac,
               'HTTP_X_ARMGUARD_TIMESTAMP': ts, 'HTTP_X_ARMGUARD_NONCE': nonce, 'HTTP_X_ARMGUARD_SIGNATURE': sig}
        if tamper:
            body = body.replace(b'Withdrawal', b'Return')
        if method == 'GET':
            return self.client.get(full, **hdr)
        return self.client.post(full, data=body, content_type='application/json', **hdr)

    # ── security ───────────────────────────────────────────────────────────
    def test_key_stored_only_as_hash(self):
        self.client_obj.refresh_from_db()
        self.assertNotIn(self.key, self.client_obj.api_key_hash)
        self.assertTrue(self.client_obj.check_api_key(self.key))

    def test_ping_ok(self):
        r = self.call('GET', 'ping/')
        self.assertEqual(r.status_code, 200, r.content)

    def test_wrong_key(self):
        self.assertEqual(self.call('GET', 'ping/', key='agl_' + 'x' * 40).status_code, 401)

    def test_unapproved_app_hash(self):
        self.assertEqual(self.call('GET', 'ping/', app_hash='b' * 64).status_code, 403)

    def test_unregistered_mac(self):
        self.assertEqual(self.call('GET', 'ping/', mac='11:22:33:44:55:66').status_code, 403)
        self.assertTrue(LocalAccessLog.objects.filter(success=False).exists())

    def test_expired_timestamp(self):
        self.assertEqual(self.call('GET', 'ping/', ts=int(time.time()) - 3600).status_code, 401)

    def test_replay_rejected(self):
        n = str(uuid.uuid4())
        self.assertEqual(self.call('GET', 'ping/', nonce=n).status_code, 200)
        self.assertEqual(self.call('GET', 'ping/', nonce=n).status_code, 401)

    def test_tampered_body_rejected(self):
        p = {'transactions': [{'client_uuid': str(uuid.uuid4()), 'fields': {'transaction_type': 'Withdrawal'}}]}
        self.assertEqual(self.call('POST', 'sync/', p, tamper=True).status_code, 401)

    def test_disabled_client(self):
        LocalClient.objects.filter(pk=self.client_obj.pk).update(is_active=False)
        self.assertEqual(self.call('GET', 'ping/').status_code, 403)

    # ── offline sync ───────────────────────────────────────────────────────
    def _withdrawal(self, cid):
        return {'client_uuid': cid, 'created_at': '2026-11-23T05:00:00+00:00', 'operator': 'Sgt Test',
                'fields': {'transaction_type': 'Withdrawal', 'personnel': self.per.Personnel_ID,
                           'pistol': self.pistol.item_id, 'issuance_type': 'TR (Temporary Receipt)',
                           'return_by': '2030-01-01T08:00', 'purpose': 'Duty Sentinel'}}

    def test_sync_withdrawal_then_return_and_no_duplicates(self):
        w, r_ = str(uuid.uuid4()), str(uuid.uuid4())
        batch = [self._withdrawal(w),
                 {'client_uuid': r_, 'created_at': '2026-11-23T06:00:00+00:00', 'operator': 'Sgt Test',
                  'fields': {'transaction_type': 'Return', 'personnel': self.per.Personnel_ID,
                             'pistol': self.pistol.item_id}}]
        res = self.call('POST', 'sync/', {'transactions': batch}).json()['results']
        self.assertEqual([x['status'] for x in res], ['accepted', 'accepted'], res)
        self.pistol.refresh_from_db()
        self.assertEqual(self.pistol.item_status, 'Available')
        # same batch again -> nothing applied twice
        res2 = self.call('POST', 'sync/', {'transactions': batch}).json()['results']
        self.assertTrue(all(x.get('duplicate') for x in res2))
        self.assertEqual(Transaction.objects.count(), 2)
        self.assertEqual(SyncedTransaction.objects.count(), 2)

    def test_conflict_is_rejected_with_reason(self):
        self.pistol.item_condition = 'Unserviceable'
        self.pistol.save()
        res = self.call('POST', 'sync/', {'transactions': [self._withdrawal(str(uuid.uuid4()))]}).json()['results']
        self.assertEqual(res[0]['status'], 'rejected')
        self.assertTrue(res[0]['error'])
        self.assertEqual(Transaction.objects.count(), 0)


    def test_return_includes_issued_accessories(self):
        from armguard.apps.inventory.models import Accessory
        Accessory.objects.create(type='Pistol Holster', quantity=10)
        w = self._withdrawal(str(uuid.uuid4()))
        w['fields']['include_pistol_holster'] = True
        w['fields']['pistol_holster_quantity'] = 1
        res = self.call('POST', 'sync/', {'transactions': [w]}).json()['results']
        self.assertEqual(res[0]['status'], 'accepted', res)
        ret = {'client_uuid': str(uuid.uuid4()), 'created_at': '2026-11-23T07:00:00+00:00', 'operator': 'Sgt Test',
               'fields': {'transaction_type': 'Return', 'personnel': self.per.Personnel_ID,
                          'pistol': self.pistol.item_id}}
        res = self.call('POST', 'sync/', {'transactions': [ret]}).json()['results']
        self.assertEqual(res[0]['status'], 'accepted', res)
