"""Keeps the app's private key unreadable in a dump of the database.

It does not protect a server whose configuration somebody can read: the key comes
from NetBox's SECRET_KEY.
"""

import base64
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

_INFO = b"netbox-kopexa private key v1"


class Unreadable(Exception):
    """The key was stored with another SECRET_KEY, or the row is damaged."""


def _cipher(secret: str) -> AESGCM:
    key = HKDF(algorithm=SHA256(), length=32, salt=None, info=_INFO).derive(secret.encode())
    return AESGCM(key)


def seal(text: str, secret: str) -> str:
    nonce = os.urandom(12)
    data = nonce + _cipher(secret).encrypt(nonce, text.encode(), _INFO)
    return base64.b64encode(data).decode()


def unseal(sealed: str, secret: str) -> str:
    try:
        data = base64.b64decode(sealed, validate=True)
        return _cipher(secret).decrypt(data[:12], data[12:], _INFO).decode()
    except (ValueError, InvalidTag) as error:
        raise Unreadable from error
