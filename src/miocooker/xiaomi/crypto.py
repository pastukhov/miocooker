# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""Mi Cloud request signing with RC4.

Ported from AlexxIT/go2rtc's Xiaomi client through xiaomiqtt, both MIT;
the permission notice is reproduced in NOTICE.
"""

import base64
import hashlib
import os
import struct
import time

from cryptography.hazmat.decrepit.ciphers.algorithms import ARC4
from cryptography.hazmat.primitives.ciphers import Cipher


def rc4_drop1024(key: bytes, data: bytes) -> bytes:
  cipher = Cipher(ARC4(key), mode=None).encryptor()
  cipher.update(bytes(1024))
  return cipher.update(data)


def b64(data: bytes) -> str:
  return base64.b64encode(data).decode("ascii")


def make_nonce() -> bytes:
  return os.urandom(8) + struct.pack(">I", int(time.time()) // 60)


def cloud_signature(path: str, values: dict[str, str], signed_nonce: bytes,
                    method: str = "POST") -> str:
  parts = [method, path, f"data={values['data']}"]
  if "rc4_hash__" in values:
    parts.append(f"rc4_hash__={values['rc4_hash__']}")
  parts.append(b64(signed_nonce))
  return b64(hashlib.sha1("&".join(parts).encode()).digest())


def encrypt_cloud_request(security: bytes, path: str, data: str, nonce: bytes | None = None,
                          *, method: str = "POST") -> tuple[dict[str, str], bytes]:
  """Return the form fields of an ENCRYPT-RC4 request and the signed nonce.

  The signed nonce is the key of the encrypted response.
  """
  nonce = make_nonce() if nonce is None else nonce
  signed = hashlib.sha256(security + nonce).digest()
  values = {"data": data}
  values["rc4_hash__"] = cloud_signature(path, values, signed, method)
  values = {k: b64(rc4_drop1024(signed, v.encode())) for k, v in values.items()}
  values["signature"] = cloud_signature(path, values, signed, method)
  values["_nonce"] = b64(nonce)
  return values, signed
