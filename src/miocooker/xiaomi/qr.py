# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""Recover Xiaomi authorization using the account QR flow.

Ported from xiaomiqtt (MIT; the permission notice is reproduced in NOTICE).
"""

import json
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp

from .errors import AuthenticationError
from .files import atomic_write

ACCOUNT = "https://account.xiaomi.com"
QR_HOST = "account.xiaomi.com"
MAX_BODY = 256 * 1024


def announce(message: str) -> None:
  """Print at once, also when stdout is a pipe: the reader has to act on it."""
  print(message, flush=True)


def known_host(host: str) -> bool:
  """The account service and its long-polling hosts, with or without a region."""
  polling = f"lp.{QR_HOST}"
  return host in (QR_HOST, polling) or host.endswith(f".{polling}")


def check_url(value: str, scheme: str, hosts: frozenset[str]) -> str:
  """Accept only the account service, its long-polling hosts, or test hosts."""
  url = urlsplit(value) if isinstance(value, str) else None
  if url is None or url.scheme != scheme or url.username or url.password:
    raise AuthenticationError("Xiaomi QR service returned an unexpected location")
  host = url.hostname or ""
  trusted = scheme == "https" and known_host(host)
  if host not in hosts and not trusted:
    raise AuthenticationError("Xiaomi QR service returned an unexpected location")
  return value


async def body(session: aiohttp.ClientSession, url: str, timeout: int, *, params=None) -> bytes:
  async with session.get(
    url, params=params, allow_redirects=False, timeout=aiohttp.ClientTimeout(total=timeout),
  ) as response:
    if response.status != 200:
      raise AuthenticationError(f"Xiaomi QR service HTTP {response.status}")
    result = bytearray()
    async for chunk in response.content.iter_chunked(32 * 1024):
      result.extend(chunk)
      if len(result) > MAX_BODY:
        raise AuthenticationError("Xiaomi QR service response exceeds size limit")
    return bytes(result)


async def login(session: aiohttp.ClientSession, credentials: Path, qr_image: Path, *,
                account: str = ACCOUNT, hosts: frozenset[str] = frozenset(),
                scheme: str = "https", announce=announce) -> dict[str, str]:
  """Run the QR sign-in, save userId and passToken, and return the saved pair.

  The QR image is deleted once the sign-in is confirmed or has expired.
  `account`, `hosts` and `scheme` exist for tests that serve the flow locally.
  """
  if qr_image.resolve() == credentials.resolve():
    raise ValueError("QR image and credentials must be different files")
  try:
    initial = await body(session, f"{account}/longPolling/loginUrl", 12, params={
      "sid": "xiaomiio", "_qrsize": 300, "callback": "https://sts.api.io.mi.com/sts", "_json": "true",
    })
    result = json.loads(initial.removeprefix(b"&&&START&&&"))
    qr_url = check_url(result["qr"], scheme, hosts)
    polling_url = check_url(result["lp"], scheme, hosts)
    png = await body(session, qr_url, 12)
    if not png.startswith(b"\x89PNG\r\n\x1a\n"):
      raise AuthenticationError("Xiaomi QR service did not return a PNG")
    atomic_write(qr_image, png)
    announce(f"Open {qr_image.resolve()} and scan the QR code in Xiaomi Home.")
    try:
      response = await body(session, polling_url, 310)
      signed = json.loads(response.removeprefix(b"&&&START&&&"))
      saved = {"userId": signed["userId"], "passToken": signed["passToken"]}
      if not all(isinstance(value, str) and value for value in saved.values()):
        raise AuthenticationError("Xiaomi QR sign-in was not confirmed")
      atomic_write(credentials, json.dumps(saved, separators=(",", ":")).encode())
    finally:
      qr_image.unlink(missing_ok=True)
  except (aiohttp.ClientError, TimeoutError, ValueError, TypeError, KeyError):
    raise AuthenticationError("Xiaomi QR sign-in failed or expired") from None
  return saved
