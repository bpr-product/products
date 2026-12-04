"""Opt-in real PostgreSQL tests for account ownership and integration persistence."""
from datetime import datetime,timedelta,timezone
from uuid import uuid4
from backend.source.dal.repositories.account_repository import AccountRepository,digest
from backend.source.dal.repositories.connection_repository import ConnectionRepository
from backend.source.dal.repositories.project_repository import ProjectRepository
from backend.source.service.integrations.contracts import Credential
from backend.source.service.integrations.credentials import CredentialStore
from cryptography.fernet import Fernet
from tests.support import PostgresCase


class AccountDatabaseTests(PostgresCase):
    def test_adopt_existing_projects_and_isolate_users(self):
        legacy=self.registry.create('Existing project')
        accounts=AccountRepository(self.engine,self.ns)
        a=accounts.create_verified('alice@example.test','Alice','test-hash')
        b=accounts.create_verified('bob@example.test','Bob','test-hash')
        self.assertEqual(ProjectRepository(self.engine,self.ns,a).list(),[])
        accounts.db.execute('UPDATE projects SET user_id=CAST(? AS uuid) WHERE id=? AND user_id IS NULL',(a,legacy['id']))
        one=ProjectRepository(self.engine,self.ns,a);two=ProjectRepository(self.engine,self.ns,b)
        self.assertEqual(one.get(legacy['id'])['name'],'Existing project')
        self.assertEqual(two.list(),[])
        with self.assertRaises(KeyError):two.get(legacy['id'])
        with self.assertRaises(KeyError):two.delete(legacy['id'])
        other=two.create('Existing project')
        self.assertNotEqual(legacy['id'],other['id'])
        self.assertEqual(len(other['id']),22)
        self.assertEqual(self.registry.list(),[])

    def test_session_and_oauth_request_are_bound_and_single_use(self):
        accounts=AccountRepository(self.engine,self.ns)
        a=accounts.create_verified('alice@example.test','Alice','test-hash');b=accounts.create_verified('bob@example.test','Bob','test-hash')
        ta=accounts.start(a);tb=accounts.start(b)
        sa=accounts.session(ta);sb=accounts.session(tb)
        self.assertEqual(str(sa['user_id']),a)
        self.assertEqual(sa['session_id'],digest(ta))
        connections=ConnectionRepository(self.engine,self.ns)
        connections.save_request(sa['session_id'],'github','state','ciphertext')
        self.assertIsNone(connections.consume_request(sb['session_id'],'github','state'))
        self.assertEqual(connections.consume_request(sa['session_id'],'github','state'),'ciphertext')
        self.assertIsNone(connections.consume_request(sa['session_id'],'github','state'))
        accounts.end(ta);self.assertIsNone(accounts.session(ta))

    def test_authorization_status_and_cancellation_are_session_bound(self):
        accounts=AccountRepository(self.engine,self.ns)
        a=accounts.create_verified('alice@example.test','Alice','test-hash')
        b=accounts.create_verified('bob@example.test','Bob','test-hash')
        sa=accounts.session(accounts.start(a))['session_id']
        sb=accounts.session(accounts.start(b))['session_id']
        repo=ConnectionRepository(self.engine,self.ns)
        repo.save_request(sa,'github','state','ciphertext')
        attempt=digest('state')
        self.assertEqual(repo.request_status(sa,'github',attempt),'pending')
        self.assertEqual(repo.request_status(sb,'github',attempt),'expired')
        self.assertEqual(repo.cancel_request(sb,'github',attempt),'expired')
        self.assertEqual(repo.consume_request(sa,'github','state'),'ciphertext')
        self.assertEqual(repo.request_status(sa,'github',attempt),'processing')
        self.assertEqual(repo.cancel_request(sa,'github',attempt),'processing')
        repo.finish_request(sa,'github','state',True)
        self.assertEqual(repo.request_status(sa,'github',attempt),'connected')
        self.assertIsNone(repo.consume_request(sa,'github','state'))
        repo.save_request(sa,'github','second','ciphertext')
        self.assertEqual(repo.cancel_request(sa,'github',digest('second')),'cancelled')
        self.assertIsNone(repo.consume_request(sa,'github','second'))

    def test_forget_redacts_dependent_conversation_replies(self):
        from backend.source.dal.repositories.chat_repository import ChatRepository
        from backend.source.dal.repositories.memory_repository import MemoryRepository
        db=self.new_database();chats=ChatRepository(db);repo=MemoryRepository(db)
        cid=chats.create()['id']
        first=chats.append(cid,'user','tell','Sensitive project Omega',request_id='req1')
        chats.append(cid,'assistant','tell','Noted',request_id='req1')
        chats.append(cid,'user','conversation','What should I do?',request_id='req2')
        second=chats.append(cid,'assistant','conversation','A paraphrase without the secret',{'context_message_ids':[first['id']]},request_id='req2')
        chats.append(cid,'user','conversation','Why?',request_id='req3')
        chats.append(cid,'assistant','conversation','Another paraphrase',{'context_message_ids':[second['id']]},request_id='req3')
        repo.redact_chats(['sensitive project omega'],set(),set())
        self.assertTrue(all(m['content'].startswith('[removed:') for m in chats.messages(cid)))

    def test_connection_ownership_encryption_and_cascade(self):
        accounts=AccountRepository(self.engine,self.ns)
        a=accounts.create_verified('alice@example.test','Alice','test-hash');b=accounts.create_verified('bob@example.test','Bob','test-hash')
        repo=ConnectionRepository(self.engine,self.ns)
        cid=str(uuid4());now=datetime.now(timezone.utc)
        credential=Credential('synthetic','synthetic-refresh',now+timedelta(hours=8),now+timedelta(days=180))
        cipher=CredentialStore(Fernet.generate_key().decode())
        encrypted=cipher.encrypt(cid,{'access_token':credential.access_token})
        repo.save(a,'github',cid,'123','alice',encrypted,credential)
        self.assertIsNone(repo.get(b,'github'))
        self.assertEqual(repo.get(a,'github')['ciphertext'],encrypted)
        repo.add_resource(cid,'repository',{'external_id':'7','name':'acme/atlas','container_id':'10'})
        self.assertEqual(repo.resource(cid,'repository','ACME/ATLAS')['external_id'],'7')
        repo.remove(b,'github');self.assertIsNotNone(repo.get(a,'github'))
        repo.remove(a,'github');self.assertIsNone(repo.get(a,'github'));self.assertEqual(repo.resources(cid),[])
        self.assertEqual(repo.db.execute('SELECT count(*) FROM connection_credentials').fetchone()[0],0)

    def test_registration_verification_and_recovery(self):
        from unittest.mock import patch
        from urllib.parse import parse_qs,urlsplit
        from backend.source.service.accounts.lifecycle import AccountService,AccountError
        from backend.source.utils import config
        from backend.source.dal.repositories.notification_repository import NotificationRepository
        accounts=AccountRepository(self.engine,self.ns)
        service=AccountService(accounts)
        key=Fernet.generate_key().decode()
        def token():
            row=accounts.db.execute('SELECT id,ciphertext FROM notifications WHERE token_hash IS NOT NULL ORDER BY created_at DESC LIMIT 1').fetchone()
            value=CredentialStore(key).decrypt('notification:'+str(row['id']),row['ciphertext'])
            return parse_qs(urlsplit(value['link']).fragment)['token'][0]
        email='alice@example.com';password='A long unique passphrase for testing!'
        with patch.multiple(config,CREDENTIAL_KEYS=key,APP_URL='http://localhost:5173',SMTP_HOST='127.0.0.1',SMTP_PORT=1025,SMTP_SECURITY='local',MAIL_FROM='no-reply@example.com',SMTP_USERNAME='',SMTP_PASSWORD='',PASSWORD_BREACH_CHECK=False):
            legacy=self.registry.create('Old workspace')
            service.register('Alice',email,password)
            self.assertIsNone(accounts.by_email(email))
            first=token()
            with self.assertRaises(AccountError):service.verify_email(first,'incorrect')
            service.verify_email(first,password)
            with self.assertRaises(AccountError):service.verify_email(first,password)
            user=accounts.by_email(email);uid=str(user['id'])
            self.assertEqual(ProjectRepository(self.engine,self.ns,uid).list(),[])
            self.assertEqual(self.registry.get(legacy['id'])['name'],'Old workspace')
            self.assertEqual(accounts.db.execute('SELECT count(*) FROM notifications WHERE token_hash IS NOT NULL').fetchone()[0],0)
            a=accounts.start(uid);b=accounts.start(uid)
            service.recovery(email);recovery=token()
            service.reset(recovery,'Another unique testing passphrase!')
            self.assertIsNone(accounts.session(a));self.assertIsNone(accounts.session(b))
            with self.assertRaises(AccountError):service.reset(recovery,password)
            queue=NotificationRepository(self.engine,self.ns)
            row=queue.claim();self.assertIsNotNone(row);self.assertIsNone(queue.claim())
            queue.finish(row,False);self.assertIsNone(queue.claim())

    def test_session_revocation_is_owner_scoped(self):
        accounts=AccountRepository(self.engine,self.ns)
        a=accounts.create_verified('alice@example.com','Alice','test-hash')
        b=accounts.create_verified('bob@example.com','Bob','test-hash')
        ta=accounts.start(a);tb=accounts.start(b)
        sb=accounts.session(tb)
        accounts.revoke(a,sb['public_id'])
        self.assertIsNotNone(accounts.session(tb))
        accounts.revoke_all(a)
        self.assertIsNone(accounts.session(ta));self.assertIsNotNone(accounts.session(tb))

    def test_action_claim_is_atomic_and_chat_scoped(self):
        from backend.source.dal.repositories.chat_repository import ChatRepository
        chats=ChatRepository(self.new_database())
        cid=chats.create()['id'];other=chats.create()['id']
        proposal={'type':'send_email','status':'pending','draft':{'to':'recipient@example.com','subject':'Hi','body':'Hi'}}
        mid=chats.append(cid,'assistant','action','Review',{'action':proposal})['id']
        self.assertIsNone(chats.transition_action(other,mid,'pending','executing','Sending',latest=True))
        self.assertEqual(chats.transition_action(cid,mid,'pending','executing','Sending',latest=True)['payload']['action']['status'],'executing')
        self.assertIsNone(chats.transition_action(cid,mid,'pending','executing','Sending',latest=True))
        self.assertEqual(chats.transition_action(cid,mid,'executing','sent','Sent',receipt='test-receipt')['payload']['action']['receipt'],'test-receipt')
        self.assertIsNone(chats.transition_action(cid,mid,'pending','cancelled','Cancelled'))
