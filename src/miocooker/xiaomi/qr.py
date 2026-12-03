# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""Recover Xiaomi authorization using the account QR flow.

Ported from xiaomiqtt (MIT; the permission notice is reproduced in NOTICE).
"""

import json
import time
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp

from .errors import AuthenticationError, CodeExpired
from .files import atomic_write

ACCOUNT = "https://account.xiaomi.com"
QR_HOST = "account.xiaomi.com"
MAX_BODY = 256 * 1024
QR_WAIT = 300  # seconds to keep offering codes; one code lives about a hundred
PARAMS = {
  "sid": "xiaomiio", "_qrsize": 300, "callback": "https://sts.api.io.mi.com/sts", "_json": "true",
}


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


async def login(session: aiohttp.ClientSession, credentials: Path, qr_image: Path | None = None, *,
                account: str = ACCOUNT, hosts: frozenset[str] = frozenset(),
                scheme: str = "https", announce=announce, wait: float = QR_WAIT,
                show=None) -> dict[str, str]:
  """Run the QR sign-in, save userId and passToken, and return the saved pair.

  A code lives about a hundred seconds, less than the account service promises,
  so a poll that ends without a sign-in is followed by a new code, until `wait`
  seconds have passed. Each code is written over `qr_image`, which is deleted
  once the sign-in is confirmed or the time is up, or handed to `show(png)`
  instead, for a page that displays it. `account`, `hosts` and `scheme` exist
  for tests that serve the flow locally.
  """
  if show is None:
    if qr_image is None:
      raise ValueError("A QR image path is needed without a callback to show it")
    if qr_image.resolve() == credentials.resolve():
      raise ValueError("QR image and credentials must be different files")
  saved, shown = None, False
  deadline = time.monotonic() + max(wait, 0)
  try:
    while saved is None:
      initial = await body(session, f"{account}/longPolling/loginUrl", 12, params=PARAMS)
      result = json.loads(initial.removeprefix(b"&&&START&&&"))
      qr_url = check_url(result["qr"], scheme, hosts)
      polling_url = check_url(result["lp"], scheme, hosts)
      png = await body(session, qr_url, 12)
      if not png.startswith(b"\x89PNG\r\n\x1a\n"):
        raise AuthenticationError("Xiaomi QR service did not return a PNG")
      if show is None:
        atomic_write(qr_image, png)
        if shown:
          announce(f"The QR code has expired; open {qr_image.resolve()} again for a new one.")
        else:
          announce(f"Open {qr_image.resolve()} and scan the QR code in Xiaomi Home.")
        shown = True
      else:
        show(png)
      try:
        response = await body(session, polling_url, 310)
        signed = json.loads(response.removeprefix(b"&&&START&&&"))
        saved = {"userId": signed["userId"], "passToken": signed["passToken"]}
      except (aiohttp.ClientError, TimeoutError, ValueError, TypeError, KeyError):
        pass  # the poll ended without a sign-in: the code is gone
      if saved is not None and not all(isinstance(value, str) and value for value in saved.values()):
        saved = None
      if saved is None and time.monotonic() >= deadline:
        raise CodeExpired("Xiaomi QR sign-in was not confirmed")
    atomic_write(credentials, json.dumps(saved, separators=(",", ":")).encode())
  except (aiohttp.ClientError, TimeoutError, ValueError, TypeError, KeyError):
    raise AuthenticationError("Xiaomi QR sign-in failed or expired") from None
  finally:
    if qr_image is not None:
      qr_image.unlink(missing_ok=True)
  return saved
