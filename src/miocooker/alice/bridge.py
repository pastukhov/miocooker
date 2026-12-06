# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""Bounded HTTP access to the existing local API. Commands are never retried."""

import asyncio
import json

import aiohttp

MAX_RESPONSE_BYTES = 128 * 1024
ERRORS = frozenset({"DEVICE_BUSY", "NOT_SUPPORTED_IN_CURRENT_MODE", "INVALID_VALUE", "DEVICE_UNREACHABLE"})


class BridgeError(Exception):
  def __init__(self, code="DEVICE_UNREACHABLE"):
    self.code = code
    super().__init__(code)


class BridgeClient:
  def __init__(self, session, config):
    self.session, self.config = session, config

  async def _request(self, method, path, *, timeout, body=None):
    try:
      async with self.session.request(
        method, self.config.bridge_url + path, json=body,
        headers={"Origin": self.config.bridge_url} if method == "POST" else None,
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
    except (aiohttp.ClientError, OSError, asyncio.TimeoutError):
      raise BridgeError() from None

  async def state(self):
    return await self._request("GET", "/api/state", timeout=self.config.bridge_timeout)

  async def command(self, body, *, timeout):
    value = await self._request("POST", "/api/command", body=body, timeout=timeout)
    if value.get("status") != "ok":
      raise BridgeError()
    return value
