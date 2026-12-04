"""Encrypted credentials with context binding and staged key rotation."""
import json
from cryptography.fernet import Fernet, MultiFernet, InvalidToken
from backend.source.utils import config


class CredentialError(Exception):
    pass


class CredentialStore:
    def __init__(self, keys=None):
        try:
            self.cipher=MultiFernet([Fernet(key.strip().encode('ascii')) for key in (keys if keys is not None else config.CREDENTIAL_KEYS).split(',') if key.strip()])
        except (ValueError,TypeError,UnicodeError):
            raise CredentialError('Configure a valid CREDENTIAL_KEYS value.') from None

    def encrypt(self, context, value):
        return self.cipher.encrypt(json.dumps({'context':context,'value':value},separators=(',',':')).encode()).decode()

    def decrypt(self, context, ciphertext):
        try:
            decoded=json.loads(self.cipher.decrypt(ciphertext.encode()))
            if decoded['context']!=context:
                raise ValueError()
            return decoded['value']
        except (InvalidToken,ValueError,KeyError,TypeError,AttributeError):
            raise CredentialError('Stored credentials cannot be decrypted. Check the encryption keys.') from None
