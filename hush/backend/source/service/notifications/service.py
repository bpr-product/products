"""Encrypted, bounded-retry email delivery. No notification contains logged secrets."""
import asyncio
import logging
from uuid import uuid4
from backend.source.utils.encryption import CredentialStore,CredentialError
from backend.source.dal.repositories.notification_repository import NotificationRepository
from .email import send,validate_settings,DeliveryError

logger=logging.getLogger(__name__)


def enqueue(db,email,subject,text,*,link=None,action=None,user_id=None,token_hash=None):
    validate_settings()
    key=str(uuid4())
    value={'email':email,'subject':subject,'text':text,'link':link,'action':action}
    try:cipher=CredentialStore().encrypt('notification:'+key,value)
    except CredentialError:raise DeliveryError('Email delivery is not configured.') from None
    db.execute('''INSERT INTO notifications(id,user_id,token_hash,ciphertext,expires_at)
      VALUES(CAST(? AS uuid),CAST(? AS uuid),?,?,now()+interval '1 hour')''',(key,str(user_id) if user_id else None,token_hash,cipher))


def deliver_one(repo):
    row=repo.claim()
    if not row:return False
    try:
        data=CredentialStore().decrypt('notification:'+str(row['id']),row['ciphertext'])
        send(**data,message_id=f'<{row["id"]}@hush-notification.local>')
    except (DeliveryError,CredentialError):
        repo.finish(row,False)
        logger.warning('Notification delivery attempt failed')
    else:repo.finish(row,True)
    return True


async def worker(engine,stop):
    repo=NotificationRepository(engine)
    while not stop.is_set():
        try:
            sent=await asyncio.to_thread(deliver_one,repo)
            delay=.2 if sent else 2
        except Exception:
            logger.warning('Notification queue temporarily unavailable')
            delay=5
        try:await asyncio.wait_for(stop.wait(),delay)
        except asyncio.TimeoutError:pass
