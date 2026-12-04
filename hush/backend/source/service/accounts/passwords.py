"""Password policy and trusted hash implementation; no custom crypto."""
import hashlib
import secrets
import unicodedata
import httpx
from argon2 import PasswordHasher
from argon2.exceptions import VerificationError, InvalidHashError
from backend.source.utils import config

PRODUCTION_MIN_LENGTH = 15
LOCAL_MIN_LENGTH = 1
MAX_LENGTH = 128
HASHER = PasswordHasher(time_cost=2, memory_cost=19456, parallelism=1)
DUMMY_HASH = HASHER.hash(secrets.token_urlsafe(48))
COMMON = {'password123456789', '123456789012345', 'qwertyuiopasdfgh', 'letmeinletmein123', 'passwordpassword', 'correcthorsebatterystaple'}

class PasswordPolicyError(ValueError):
    pass

class PasswordCheckUnavailable(RuntimeError):
    pass


def normalize(value):
    return unicodedata.normalize('NFC', value)


def hash_password(value):
    return HASHER.hash(normalize(value))


def verify(value, encoded):
    try:
        return HASHER.verify(encoded, normalize(value))
    except (VerificationError, InvalidHashError, TypeError, ValueError):
        return False


def minimum_length():
    from .security import app_origin
    return PRODUCTION_MIN_LENGTH if app_origin().startswith('https://') else LOCAL_MIN_LENGTH


def validate(value, email=''):
    value = normalize(value)
    minimum = minimum_length()
    if not minimum <= len(value) <= MAX_LENGTH:
        raise PasswordPolicyError(f'Use {minimum} to {MAX_LENGTH} characters.')
    # The validated HTTP origin is loopback only. Synthetic local accounts may
    # use any nonempty password. Keep the hash and session security unchanged.
    if minimum == LOCAL_MIN_LENGTH:
        return value
    if not config.PASSWORD_BREACH_CHECK:
        raise PasswordCheckUnavailable('Password safety check is not configured.')
    if value.casefold() in COMMON or value.casefold() == email.casefold() or len(set(value)) < 3:
        raise PasswordPolicyError('Choose a less common password.')
    if config.PASSWORD_BREACH_CHECK:
        hashed = hashlib.sha1(value.encode('utf-8')).hexdigest().upper()
        try:
            result = httpx.get('https://api.pwnedpasswords.com/range/'+hashed[:5], headers={'Add-Padding':'true','User-Agent':'HUSH password safety'}, timeout=5, follow_redirects=False)
            result.raise_for_status()
            matches = [line.split(':',1) for line in result.text.splitlines() if ':' in line]
            if not matches:
                raise ValueError('Empty breach response')
            if any(suffix == hashed[5:] and int(count.strip()) > 0 for suffix,count in matches):
                raise PasswordPolicyError('This password appears in known breaches. Choose another.')
        except PasswordPolicyError:
            raise
        except (httpx.HTTPError,ValueError):
            raise PasswordCheckUnavailable('Password safety check is temporarily unavailable. Try again.') from None
    return value
