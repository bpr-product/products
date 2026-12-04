"""Account email templates; shared durable notification delivery."""
import logging
from sqlalchemy.exc import SQLAlchemyError
from backend.source.dal.repositories.account_repository import digest
from backend.source.service.accounts.security import app_origin
from backend.source.service.notifications.email import validate_settings,DeliveryError
from backend.source.service.notifications.service import enqueue
logger=logging.getLogger(__name__)

def send_link(db,email, purpose, token, uid=None):
    texts = {
        'registration':('Verify your email','Confirm your email and the password you chose to create your account.','Verify email'),
        'verification':('Verify your email','Confirm your email to unlock your workspace.','Verify email'),
        'recovery':('Reset your password','Choose a new password. This link expires in 30 minutes.','Reset password'),
        'reauthentication':('Confirm your identity','Confirm this request in the same browser. This link expires in 10 minutes.','Confirm identity'),
        'email_change':('Confirm your new email','Sign in to your account to confirm this email change.','Confirm email'),
    }
    title,text,action = texts[purpose]
    # Fragment avoids sending the secret in HTTP access logs and referrers.
    screen = {'registration':'verify','verification':'verify','recovery':'reset','email_change':'email-change','reauthentication':'reauth'}[purpose]
    enqueue(db,email,title,text,link=f'{app_origin()}/#auth={screen}&token={token}',action=action,user_id=uid,token_hash=digest(token))


def notify(db,email,subject,message,uid=None):
    try:enqueue(db,email,subject,message,user_id=uid)
    except (DeliveryError,SQLAlchemyError):logger.warning('Account security notification could not be queued')
