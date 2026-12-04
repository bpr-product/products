"""Password hashing and strict same-origin browser security."""
import hashlib
import hmac
import secrets
from urllib.parse import urlsplit
from backend.source.utils import config


def legacy_password_hash(password, salt=None):
    salt = salt or secrets.token_hex(16)
    raw = hashlib.scrypt(password.encode('utf-8'), salt=bytes.fromhex(salt), n=32768, r=8,p=3, maxmem=128*1024*1024, dklen=32)
    return 'scrypt$'+salt+'$'+raw.hex()


def password_hash(password):
    from .passwords import hash_password
    return hash_password(password)


def verify_password(password, encoded):
    from .passwords import verify
    if isinstance(encoded,str) and encoded.startswith('$argon2'):
        return verify(password,encoded)
    try:
        scheme,salt,_ = encoded.split('$')
        return scheme=='scrypt' and hmac.compare_digest(legacy_password_hash(password,salt),encoded)
    except (TypeError,ValueError,AttributeError):
        return False


def app_origin():
    url = urlsplit(config.APP_URL)
    if not url.hostname or url.username or url.password or url.path not in ('','/') or url.query or url.fragment:
        raise RuntimeError('APP_URL must be the public origin, without a path.')
    if url.scheme != 'https' and not (url.scheme=='http' and url.hostname in ('localhost','127.0.0.1','::1')):
        raise RuntimeError('APP_URL requires HTTPS outside local development.')
    return f'{url.scheme}://{url.netloc}'


def cookie_name():
    return '__Host-hush_session' if app_origin().startswith('https://') else 'hush_session'
