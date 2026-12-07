# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""Send changes observed through the gateway to the Yandex notification API."""

import asyncio
import copy
import ipaddress
import json
import logging
import math
import re
from collections.abc import Awaitable, Callable
from email.utils import parsedate_to_datetime
from random import uniform
from time import monotonic, time
from urllib.parse import urlsplit

import aiohttp

LOG = logging.getLogger(__name__)


def _callback_origin(value: str) -> str:
  """Keep the owner token on Yandex; allow literal loopback HTTP for simulation."""
  parsed = urlsplit(value)
  try:
    loopback = ipaddress.ip_address(parsed.hostname or "").is_loopback
  except ValueError:
    loopback = False
  allowed = (
    parsed.scheme == "https" and parsed.hostname == "dialogs.yandex.net" and parsed.port in (None, 443)
  ) or (parsed.scheme == "http" and loopback)
  if (not allowed or parsed.username is not None or parsed.password is not None
      or parsed.path not in ("", "/") or parsed.query or parsed.fragment
      or any(ord(char) < 33 for char in value)):
    raise ValueError("Notification API must use the Yandex HTTPS origin or a loopback test server")
  return value.rstrip("/")


def _state_view(state: dict) -> dict:
  """Never include unknown values or retained measurements on an offline device."""
  if not isinstance(state, dict) or not isinstance(state.get("id"), str):
    raise ValueError("Missing notification device ID")
  if state.get("status") not in ("online", "offline"):
    raise ValueError("Missing notification availability")
  result = {"id": state["id"], "status": state["status"]}
  if state["status"] == "offline":
    return result
  for group in ("capabilities", "properties"):
    known = {}
    for item in state.get(group, []):
      value = item.get("state", {})
      if (not isinstance(item.get("type"), str) or not isinstance(value.get("instance"), str)
          or value.get("value") is None
          or isinstance(value["value"], float) and not math.isfinite(value["value"])):
        continue
      key = (item["type"], value["instance"])
      known[key] = {"type": item["type"], "state": {
        "instance": value["instance"], "value": copy.deepcopy(value["value"]),
      }}
    if known:
      result[group] = [known[key] for key in sorted(known)]
  return result


def _retry_after_seconds(value: str | None) -> float:
  if not value:
    return 0
  try:
    delay = float(value)
  except ValueError:
    try:
      delay = parsedate_to_datetime(value).timestamp() - time()
    except (ValueError, TypeError, OverflowError):
      return 0
  return max(0., delay) if math.isfinite(delay) else 0.


class Notifier:
  """Poll a read-only snapshot and report changed state for one linked owner.

  There are at most two pending events: the latest discovery and state changes.
  Retrying preserves event timestamps. A newer observation replaces a pending
  event without resetting the retry deadline. Relinking clears all old work.
  """

  def __init__(
    self, session: aiohttp.ClientSession, *, skill_id: str, token: str, user_id: str,
    get_snapshot: Callable[[], Awaitable[tuple[dict, dict]]],
    is_linked: Callable[[], bool], generation: Callable[[], int],
    interval: float = 2., base_url: str = "https://dialogs.yandex.net", metrics=None,
  ):
    if not isinstance(skill_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", skill_id):
      raise ValueError("Invalid Yandex skill ID")
    if not isinstance(token, str) or not token or any(ord(char) < 33 for char in token):
      raise ValueError("A valid Yandex skill owner token is required")
    if not isinstance(user_id, str) or not user_id:
      raise ValueError("A provider user ID is required")
    if isinstance(interval, bool) or not math.isfinite(interval) or interval <= 0:
      raise ValueError("Notification poll interval must be finite and positive")
    self.session = session
    self.skill_id, self.token, self.user_id = skill_id, token, user_id
    self.get_snapshot, self.is_linked, self.generation = get_snapshot, is_linked, generation
    self.interval = interval
    self.base_url = _callback_origin(base_url)
    self._lock = asyncio.Lock()
    self._generation: int | None = None
    self._discovery: dict | None = None
    self._state: dict | None = None
    self._pending: dict[str, dict] = {}
    self._blocked = False
    self._retry_at = 0.
    self._failures = 0
    self._last_ts = 0.
    self.metrics = metrics

  @property
  def backlog(self) -> tuple[int, bool]:
    """The reports waiting to be accepted, and whether they are stopped for good."""
    return len(self._pending), self._blocked

  async def run(self) -> None:
    while True:
      await self.tick()
      await asyncio.sleep(self.interval)

  async def tick(self) -> None:
    """Observe once and attempt due notifications; waiting is owned by run()."""
    async with self._lock:
      generation = self.generation()
      if generation != self._generation or not self.is_linked():
        self._reset(generation)
      if not self.is_linked() or self._blocked:
        return
      try:
        discovery, raw_state = await self.get_snapshot()
        state = _state_view(raw_state)
      except Exception as error:
        # Exception messages can contain gateway credentials or HTTP headers.
        LOG.warning("Notification snapshot unavailable (%s)", type(error).__name__)
        return
      if not self._same_link():
        return
      discovery_changed = self._discovery is not None and discovery != self._discovery
      if discovery_changed:
        self._queue("discovery", {"user_id": self.user_id})
      self._discovery = copy.deepcopy(discovery)
      state_changed = self._observe_state(state)
      if state_changed or discovery_changed and "state" in self._pending:
        self._queue("state", {"user_id": self.user_id, "devices": [state]})
      if monotonic() < self._retry_at:
        return
      # Advertise new capabilities before reporting values for those capabilities.
      for kind in ("discovery", "state"):
        if not self._same_link():
          return
        if kind not in self._pending:
          continue
        accepted = await self._send(kind, self._pending[kind])
        if not self._same_link() or not accepted:
          return
        self._pending.pop(kind, None)

  def _reset(self, generation: int) -> None:
    self._generation = generation
    self._discovery = self._state = None
    self._pending.clear()
    self._blocked = False
    self._retry_at = 0.
    self._failures = 0

  def _same_link(self) -> bool:
    generation = self.generation()
    if generation != self._generation or not self.is_linked():
      self._reset(generation)
      return False
    return True

  def _observe_state(self, current: dict) -> bool:
    previous = self._state or {}
    identity_changed = any(current.get(key) != previous.get(key) for key in ("id", "status"))
    changed = identity_changed
    merged = {"id": current["id"], "status": current["status"]}
    if current["status"] == "online":
      for group in ("capabilities", "properties"):
        known = {(item["type"], item["state"]["instance"]): item
                 for item in previous.get(group, [])} if not identity_changed else {}
        for item in current.get(group, []):
          key = (item["type"], item["state"]["instance"])
          if item != known.get(key):
            changed = True
          known[key] = item
        if known:
          merged[group] = [known[key] for key in sorted(known)]
    self._state = copy.deepcopy(merged)
    return changed

  def _queue(self, kind: str, payload: dict) -> None:
    self._last_ts = max(time(), math.nextafter(self._last_ts, math.inf))
    self._pending[kind] = {"ts": self._last_ts, "payload": copy.deepcopy(payload)}

  def _retry(self, retry_after: str | None = None) -> None:
    base = min(60., 2. ** min(self._failures, 6))
    self._failures = min(self._failures + 1, 7)
    delay = max(min(60., base + uniform(0., base / 4)), _retry_after_seconds(retry_after))
    self._retry_at = monotonic() + delay

  async def _send(self, kind: str, body: dict) -> bool:
    outcome = "deferred"  # a send cut short before an answer counts as one to try again
    try:
      async with self.session.post(
        f"{self.base_url}/api/v1/skills/{self.skill_id}/callback/{kind}",
        headers={"Authorization": f"OAuth {self.token}"}, json=body,
        allow_redirects=False, timeout=aiohttp.ClientTimeout(total=2),
      ) as response:
        # Limit untrusted response bodies and never log their messages.
        raw = await response.content.read(8193)
        try:
          result = json.loads(raw) if len(raw) <= 8192 else {}
        except (ValueError, UnicodeError):
          result = {}
        request_id = result.get("request_id", "-") if isinstance(result, dict) else "-"
        if (not isinstance(request_id, str) or self.token in request_id
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", request_id)):
          request_id = "-"
        if response.status == 202:
          LOG.info("Yandex callback %s accepted request_id=%s", kind, request_id)
          self._retry_at, self._failures = 0., 0
          outcome = "accepted"
          return True
        if response.status == 429 or response.status >= 500:
          self._retry(response.headers.get("Retry-After"))
          LOG.warning("Yandex callback %s deferred: HTTP %s request_id=%s",
                      kind, response.status, request_id)
          return False
        self._blocked = True
        self._pending.clear()
        outcome = "suspended"
        LOG.error("Yandex callback %s suspended until relink or restart: HTTP %s request_id=%s",
                  kind, response.status, request_id)
        return False
    except (aiohttp.ClientError, TimeoutError) as error:
      self._retry()
      LOG.warning("Yandex callback %s deferred (%s)", kind, type(error).__name__)
      return False
    finally:
      if self.metrics is not None:
        self.metrics.notifications.add(kind=kind, result=outcome)
