# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""Mi Home sign-in with a pass token and signed requests to the Mi Cloud API.

Adapted from AlexxIT/go2rtc's Xiaomi client through xiaomiqtt, both MIT;
the permission notice is reproduced in NOTICE. Only the pass-token login
and the device list are kept; no camera or MISS code is included.
"""

from __future__ import annotations

import base64
import json
import logging
import secrets
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin, urlsplit

import aiohttp

from . import REGIONS
from .crypto import encrypt_cloud_request, rc4_drop1024
from .errors import AuthenticationError, CloudError

LOG = logging.getLogger(__name__)

# The account service is global; only the API host depends on the region.
ACCOUNT = "https://account.xiaomi.com"
API_DOMAIN = "api.io.mi.com"
TIMEOUT = aiohttp.ClientTimeout(total=20)
AUTH_CODES = {-10001, -10000, -10004, 3}
REDIRECTS = (301, 302, 303, 307, 308)
DOMAINS = ("xiaomi.com", "mi.com")


def api_url(region: str) -> str:
  prefix = "" if region == "cn" else f"{region}."
  return f"https://{prefix}{API_DOMAIN}/app"


def api_region(host: str | None) -> str | None:
  """The region of an API host: api.io.mi.com is cn, de.api.io.mi.com is de."""
  if host == API_DOMAIN:
    return "cn"
  label, _, rest = (host or "").partition(".")
  return label if rest == API_DOMAIN and label in REGIONS else None


@dataclass(repr=False)
class Credentials:
  user_id: str = ""
  pass_token: str = ""
  service_token: str = ""
  c_user_id: str = ""
  security: bytes = b""

  def missing(self) -> list[str]:
    """Names only; safe to include in an authentication error."""
    return [
      name for name, value in (
        ("userId", self.user_id), ("serviceToken", self.service_token),
        ("ssecurity", self.security), ("passToken", self.pass_token),
      ) if not value
    ]


@dataclass
class CloudDevice:
  did: str
  name: str
  model: str
  host: str
  mac: str = ""
  token: str = field(default="", repr=False)
  online: bool = True

  @classmethod
  def from_cloud(cls, data: dict[str, Any]) -> CloudDevice:
    return cls(
      did=str(data["did"]),
      name=str(data.get("name") or data.get("model") or "Xiaomi device"),
      model=str(data.get("model") or ""),
      host=str(data.get("localip") or ""),
      mac=str(data.get("mac") or ""),
      token=str(data.get("token") or ""),
      online=bool(data.get("isOnline", True)),
    )


class XiaomiCloud:
  """One account on one cloud region. HTTP sessions are injected.

  `account` and `api` replace the Xiaomi endpoints; tests use them to serve
  the protocol locally. The region is read from the redirects of the sign-in.
  """

  def __init__(self, session: aiohttp.ClientSession, region: str = "cn", *,
               account: str | None = None, api: str | None = None):
    if region not in REGIONS:
      raise ValueError("Unsupported Xiaomi region")
    self.session = session
    self.region = region
    self.account = (account or ACCOUNT).rstrip("/")
    self.api = (api or api_url(region)).rstrip("/")
    self.credentials = Credentials()
    self._custom = account is not None or api is not None
    if self._custom:
      self._own = {urlsplit(self.account).hostname, urlsplit(self.api).hostname}
    # Mi Home-compatible client identity for the legacy xiaomiio API.
    self._user_agent = (
      "Android-7.1.1-1.0.0-ONEPLUS A3010-136-"
      f"{secrets.token_hex(8).upper()} APP/xiaomi.smarthome APPV/62830"
    )

  def _known(self, location: str) -> bool:
    """Xiaomi redirects stay on Xiaomi hosts over TLS; tests follow their own hosts."""
    parsed = urlsplit(location)
    hostname = parsed.hostname or ""
    if self._custom:
      return parsed.scheme in ("http", "https") and hostname in self._own
    return parsed.scheme == "https" and any(
      hostname == domain or hostname.endswith("." + domain) for domain in DOMAINS
    )

  def _follow(self, location: str) -> None:
    """Refuse redirects that leave Xiaomi and note the region they lead to."""
    if not self._known(location):
      raise AuthenticationError("Unexpected Xiaomi login redirect")
    if not self._custom and (region := api_region(urlsplit(location).hostname)):
      self.region, self.api = region, api_url(region)

  async def _login_request(self, method: str, url: str, *, form=None, params=None,
                           cookies=None) -> tuple[Any, dict[str, str]]:
    try:
      async with self.session.request(
        method, url, data=form, params=params, cookies=cookies, timeout=TIMEOUT,
        allow_redirects=False,
      ) as response:
        if response.status != 200:
          raise CloudError("Xiaomi login service is unavailable")
        body = await response.read()
        received = {name: value.value for name, value in response.cookies.items()}
        self._take_login_response(response)
    except (aiohttp.ClientError, TimeoutError):
      raise CloudError("Cannot connect to Xiaomi login service") from None
    if not body.startswith(b"&&&START&&&"):
      raise CloudError("Unexpected Xiaomi login response")
    try:
      decoded = json.loads(body[11:])
      if not isinstance(decoded, dict):
        raise ValueError
      return decoded, received
    except (ValueError, UnicodeError):
      raise CloudError("Invalid Xiaomi login response") from None

  def _take_login_fields(self, data: dict[str, Any]) -> None:
    if not isinstance(data, dict):
      raise AuthenticationError("Invalid Xiaomi authentication fields")
    for source, target in (
      ("userId", "user_id"), ("passToken", "pass_token"), ("cUserId", "c_user_id"),
      ("serviceToken", "service_token"),
    ):
      if data.get(source):
        setattr(self.credentials, target, str(data[source]))
    if data.get("ssecurity"):
      try:
        self.credentials.security = base64.b64decode(data["ssecurity"], validate=True)
      except (ValueError, TypeError):
        raise AuthenticationError("Invalid Xiaomi authentication keys") from None

  def _take_login_response(self, response: Any) -> None:
    """Read credentials wherever Xiaomi places them along the login chain."""
    for name, target in (
      ("userId", "user_id"), ("cUserId", "c_user_id"),
      ("serviceToken", "service_token"), ("passToken", "pass_token"),
    ):
      if name in response.cookies and response.cookies[name].value:
        # Empty or deletion cookies must not erase a credential from the JSON.
        setattr(self.credentials, target, response.cookies[name].value)
    extra = response.headers.get("Extension-Pragma")
    if extra:
      try:
        self._take_login_fields(json.loads(extra))
      except (ValueError, TypeError):
        raise AuthenticationError("Invalid Xiaomi authentication headers") from None

  async def _finish_auth(self, location: str) -> None:
    for _ in range(10):
      self._follow(location)
      try:
        async with self.session.get(location, timeout=TIMEOUT, allow_redirects=False) as response:
          self._take_login_response(response)
          if response.status in REDIRECTS:
            location = urljoin(location, response.headers.get("Location", ""))
            continue
          if response.status != 200:
            raise AuthenticationError("Xiaomi authentication callback failed")
          break
      except (aiohttp.ClientError, TimeoutError):
        raise CloudError("Cannot finish Xiaomi authentication") from None
    else:
      raise AuthenticationError("Too many Xiaomi login redirects")
    if missing := self.credentials.missing():
      raise AuthenticationError(
        "Xiaomi did not return complete authentication credentials (missing: "
        + ", ".join(missing) + ")"
      )

  async def login_with_token(self, user_id: str, pass_token: str) -> None:
    """Turn the userId and passToken of the QR sign-in into API credentials.

    `region` becomes the region of the account, taken from the redirects.
    """
    self.credentials = Credentials(user_id=user_id.strip(), pass_token=pass_token.strip())
    result, _ = await self._login_request(
      "GET", self.account + "/pass/serviceLogin",
      params={"_json": "true", "sid": "xiaomiio"},
      cookies={"userId": self.credentials.user_id, "passToken": self.credentials.pass_token},
    )
    if not result.get("location"):
      raise AuthenticationError("Xiaomi account credential expired; sign in again with miocooker login")
    self._take_login_fields(result)
    await self._finish_auth(str(result["location"]))

  async def request(self, path: str, params: dict[str, Any], *, retry: bool = True) -> Any:
    creds = self.credentials
    if not creds.service_token:
      raise AuthenticationError("Xiaomi account is not authenticated")
    body, signed = encrypt_cloud_request(creds.security, path, json.dumps(params, separators=(",", ":")))
    try:
      async with self.session.post(
        self.api + path,
        data=body,
        cookies={
          "userId": creds.user_id, "cUserId": creds.c_user_id,
          "serviceToken": creds.service_token, "yetAnotherServiceToken": creds.service_token,
        },
        headers={
          "MIOT-ENCRYPT-ALGORITHM": "ENCRYPT-RC4",
          "Accept-Encoding": "identity",
          "Content-Type": "application/x-www-form-urlencoded",
          "X-XIAOMI-PROTOCAL-FLAG-CLI": "PROTOCAL-HTTP2",
          "User-Agent": self._user_agent,
        },
        timeout=TIMEOUT,
        allow_redirects=False,
      ) as response:
        if response.status in (401, 403):
          result = {"code": -10001}
        elif response.status == 426:
          raise CloudError("Xiaomi cloud requires a newer client (HTTP 426)")
        elif response.status != 200:
          raise CloudError(f"Xiaomi cloud HTTP error {response.status}")
        else:
          raw = await response.read()
          try:
            result = json.loads(rc4_drop1024(signed, base64.b64decode(raw, validate=True)))
          except (ValueError, UnicodeError):
            # Some authentication errors are returned unencrypted.
            try:
              result = json.loads(raw)
            except (ValueError, UnicodeError):
              raise CloudError("Invalid Xiaomi cloud response") from None
    except (aiohttp.ClientError, TimeoutError):
      raise CloudError("Cannot connect to Xiaomi cloud") from None
    if not isinstance(result, dict):
      raise CloudError("Unexpected Xiaomi cloud response")
    code = result.get("code")
    if code in AUTH_CODES:
      if retry and creds.pass_token:
        # The service token expired: sign in again with the pass token and retry once.
        endpoints = {"account": self.account, "api": self.api} if self._custom else {}
        refreshed = XiaomiCloud(self.session, self.region, **endpoints)
        await refreshed.login_with_token(creds.user_id, creds.pass_token)
        self.credentials = refreshed.credentials
        return await self.request(path, params, retry=False)
      raise AuthenticationError("Xiaomi account needs to be authenticated again")
    if code != 0:
      shown = code if isinstance(code, int) else "unknown"
      raise CloudError(f"Xiaomi cloud rejected the request (code {shown})",
                       code=code if isinstance(code, int) else None)
    return result.get("result")

  async def devices(self) -> list[CloudDevice]:
    """All devices of the account on this region, with tokens when the cloud sends them."""
    devices: dict[str, CloudDevice] = {}
    try:
      result = await self.request("/home/device_list", {"getVirtualModel": False, "getHuamiDevices": 0})
    except CloudError as error:
      LOG.info("Device list unavailable (%s); trying the paged list", error)
      result = None
    if isinstance(result, dict) and isinstance(result.get("list"), list):
      self._add(devices, result["list"])
    if not devices:
      await self._paged_devices(devices)
    return list(devices.values())

  async def _paged_devices(self, devices: dict[str, CloudDevice]) -> None:
    start = ""
    for _ in range(100):
      result = await self.request("/v2/home/device_list_page", {"start_did": start, "limit": 200})
      if not isinstance(result, dict):
        raise CloudError("Invalid Xiaomi device list")
      self._add(devices, result.get("list", []))
      next_start = str(result.get("next_start_did") or "")
      if not result.get("has_more") or not next_start or next_start == start:
        return
      start = next_start
    raise CloudError("Xiaomi device list pagination limit exceeded")

  @staticmethod
  def _add(devices: dict[str, CloudDevice], items: Any) -> None:
    for raw in items if isinstance(items, list) else []:
      if not isinstance(raw, dict) or not raw.get("did"):
        continue
      device = CloudDevice.from_cloud(raw)
      known = devices.get(device.did)
      if known is None:
        devices[device.did] = device
      elif device.token and not known.token:
        known.token = device.token
