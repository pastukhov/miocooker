# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""Bounded HTTP access to the existing local API. Commands are never retried."""

import asyncio
import ipaddress
import json
import socket
from time import monotonic
from urllib.parse import urlsplit

import aiohttp

from .config import on_lan

MAX_RESPONSE_BYTES = 128 * 1024
ERRORS = frozenset({"DEVICE_BUSY", "NOT_SUPPORTED_IN_CURRENT_MODE", "INVALID_VALUE", "DEVICE_UNREACHABLE"})
NAMED_FOR = 30.0  # seconds a gateway named by a host name keeps the address it was resolved to


class BridgeError(Exception):
  def __init__(self, code="DEVICE_UNREACHABLE"):
    self.code = code
    super().__init__(code)


class BridgeClient:
  def __init__(self, session, config, metrics=None):
    self.session, self.config, self.metrics = session, config, metrics
    self._origin, self._resolved_at = config.bridge_url, None
    try:
      ipaddress.ip_address(urlsplit(config.bridge_url).hostname)
    except ValueError:
      # A name, such as the Compose service the gateway runs as: a request goes
      # to the address it was last resolved to, never to the name itself.
      self._origin, self._resolved_at = None, 0.0

  async def _address(self, host, timeout):
    """The first loopback or private address the name answers with; nothing else is ever asked."""
    try:
      answers = await asyncio.wait_for(
        asyncio.get_running_loop().getaddrinfo(host, None, family=socket.AF_UNSPEC, type=socket.SOCK_STREAM),
        timeout)
    except (OSError, asyncio.TimeoutError):
      raise BridgeError() from None
    for *_, (address, *_) in answers:
      try:
        found = ipaddress.ip_address(address.split("%")[0])
      except ValueError:
        continue
      if on_lan(found):
        return f"[{found}]" if found.version == 6 else str(found)
    raise BridgeError()

  async def origin(self, timeout) -> str:
    """The gateway as a request names it.

    The gateway takes a literal address for the Host header, so a name becomes
    the address it resolves to.
    """
    if self._resolved_at is None:
      return self._origin
    if self._origin is None or monotonic() - self._resolved_at > NAMED_FOR:
      parts = urlsplit(self.config.bridge_url)
      address = await self._address(parts.hostname, timeout)
      self._origin = f"{parts.scheme}://{address}" + (f":{parts.port}" if parts.port else "")
      self._resolved_at = monotonic()
    return self._origin

  async def _request(self, method, path, *, timeout, body=None):
    began, outcome = monotonic(), "ok"
    try:
      origin = await self.origin(timeout)
      async with self.session.request(
        method, origin + path, json=body,
        headers={"Origin": origin} if method == "POST" else None,
        allow_redirects=False, timeout=aiohttp.ClientTimeout(total=timeout),
      ) as response:
        data = bytearray()
        async for chunk in response.content.iter_chunked(16384):
          data.extend(chunk)
          if len(data) > MAX_RESPONSE_BYTES:
            raise BridgeError()
        try:
          value = json.loads(data)
        except (ValueError, RecursionError):
          raise BridgeError() from None
        if not isinstance(value, dict):
          raise BridgeError()
        if response.status != 200:
          code = value.get("error_code")
          raise BridgeError(code if isinstance(code, str) and code in ERRORS else "DEVICE_UNREACHABLE")
        return value
    except BridgeError as error:
      outcome = error.code
      raise
    except (aiohttp.ClientError, OSError, asyncio.TimeoutError):
      outcome = "DEVICE_UNREACHABLE"
      if self._resolved_at is not None:
        self._origin = None  # a name may have been given another address
      raise BridgeError() from None
    finally:
      # A code is one of the few the gateway answers with; a path is one of its two.
      if self.metrics is not None:
        self.metrics.answered(path, outcome, monotonic() - began)

  async def state(self):
    return await self._request("GET", "/api/state", timeout=self.config.bridge_timeout)

  async def command(self, body, *, timeout):
    value = await self._request("POST", "/api/command", body=body, timeout=timeout)
    if value.get("status") != "ok":
      raise BridgeError()
    return value
