import hashlib
import hmac
import secrets


def password(value, salt=None):
    salt = salt or secrets.token_hex(16)
    raw = hashlib.scrypt(value.encode(), salt=bytes.fromhex(salt), n=16384,r=8,p=1)
    return salt+"."+raw.hex()


def verify(value, encoded):
    return hmac.compare_digest(encoded,password(value,encoded.split(".")[0]))
