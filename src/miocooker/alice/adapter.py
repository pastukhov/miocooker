# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""One multicooker, explicit programme selection and a durable command journal."""

import asyncio
import hashlib
import json
import os
import sqlite3
import time
from datetime import datetime

from .bridge import BridgeError

ON = "devices.capabilities.on_off"
MODE = "devices.capabilities.mode"
IDLE = frozenset({"waiting", "finish", "finisha", "cancel"})
BUSY = frozenset({"running", "cooking", "precook", "start", "startp", "resume", "resumep",
                  "autokeepwarm", "keepwarm", "keep_temp"})
MESSAGES = {
  "DEVICE_UNREACHABLE": "The cooker did not confirm the command; check its state before trying again",
  "DEVICE_BUSY": "Stop the current programme before selecting another",
  "DEVICE_NOT_FOUND": "Unknown cooker",
  "INVALID_ACTION": "Unsupported or conflicting action",
  "INVALID_VALUE": "Unsupported programme or invalid value",
  "REMOTE_CONTROL_DISABLED": "Remote starts are disabled in the adapter configuration",
  "HUMAN_INVOLVEMENT_NEEDED": "Prepare the cooker, confirm stop after an uncertain command, and select a programme",
  "NOT_SUPPORTED_IN_CURRENT_MODE": "Update the bridge or check the current cooker mode",
  "INTERNAL_ERROR": "The adapter could not safely execute the request",
}


class AuthorizationRevoked(Exception):
  """Authorization expired or was revoked while a request was waiting."""


def capability(kind, instance, value):
  return {"type": kind, "state": {"instance": instance, "value": value}}


def action_result(code=None):
  return ({"status": "DONE"} if code is None else
          {"status": "ERROR", "error_code": code, "error_message": MESSAGES[code]})


def answer(device, code=None):
  return {"id": device["id"], "capabilities": [
    {"type": cap["type"], "state": {"instance": cap["state"]["instance"], "action_result": action_result(code)}}
    for cap in device["capabilities"]
  ]}


class Journal:
  """Store outcomes before acknowledging, and leave a barrier after a crash.

  IDs are retained for seven days, far beyond transport retries. A command in
  flight is never replayed, and the uncertainty barrier has no expiry.
  """

  def __init__(self, path):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    os.close(fd)
    os.chmod(path, 0o600)
    self.db = sqlite3.connect(path, timeout=0.1, isolation_level=None)
    self.db.execute("CREATE TABLE IF NOT EXISTS alice_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    self.db.execute("""CREATE TABLE IF NOT EXISTS alice_requests
      (id TEXT PRIMARY KEY, digest TEXT NOT NULL, response TEXT, created REAL NOT NULL)""")

  def close(self):
    self.db.close()

  def get(self, key, default=None):
    row = self.db.execute("SELECT value FROM alice_meta WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else default

  def put(self, key, value):
    self.db.execute("INSERT OR REPLACE INTO alice_meta VALUES (?, ?)", (key, json.dumps(value)))

  def claim(self, request_id, devices):
    digest = hashlib.sha256(json.dumps(devices, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    self.db.execute("BEGIN IMMEDIATE")
    try:
      row = self.db.execute("SELECT digest, response FROM alice_requests WHERE id=?", (request_id,)).fetchone()
      if row:
        result = ("conflict", None) if row[0] != digest else ("previous", json.loads(row[1]) if row[1] else None)
      else:
        self.db.execute("DELETE FROM alice_requests WHERE created < ? AND response IS NOT NULL", (time.time() - 7 * 86400,))
        if self.db.execute("SELECT COUNT(*) FROM alice_requests").fetchone()[0] >= 10000:
          raise ValueError("Too many requests in the command journal")
        self.db.execute("INSERT INTO alice_requests VALUES (?, ?, NULL, ?)", (request_id, digest, time.time()))
        result = "new", None
      self.db.execute("COMMIT")
      return result
    except BaseException:
      self.db.execute("ROLLBACK")
      raise

  def finish(self, request_id, response):
    self.db.execute("UPDATE alice_requests SET response=? WHERE id=?", (json.dumps(response), request_id))


class Adapter:
  def __init__(self, config, bridge, journal):
    self.config, self.bridge, self.journal = config, bridge, journal
    self.lock = asyncio.Lock()
    self.selected = None
    self.selected_until = 0
    self.catalog = journal.get("catalog", {})
    self.model = journal.get("model", None)

  def reset_selection(self):
    self.selected, self.selected_until = None, 0

  def available_programs(self):
    return {key: value for key, value in sorted(self.config.programs.items()) if value in self.catalog}

  def live_catalog(self, view):
    if not isinstance(view, dict) or view.get("setup") is not None:
      return None
    programs = view.get("programs")
    if not isinstance(programs, list) or len(programs) > 64:
      return None
    catalog, seen = {}, set()
    for program in programs:
      if not isinstance(program, dict) or not isinstance(program.get("id"), str) or program["id"] in seen:
        return None
      seen.add(program["id"])
      if program["id"] in self.config.programs.values():
        if type(program.get("warm_after")) is not bool:
          return None
        catalog[program["id"]] = {"warm_after": program["warm_after"]}
    return catalog

  async def view(self):
    try:
      value = await self.bridge.state()
    except BridgeError:
      return None
    catalog = self.live_catalog(value)
    if catalog is not None:
      if catalog != self.catalog:
        self.catalog = catalog
        self.journal.put("catalog", catalog)
      model = value.get("model")
      if isinstance(model, str) and len(model) <= 128 and model != self.model:
        self.model = model
        self.journal.put("model", model)
    return value

  def online(self, view):
    if not isinstance(view, dict) or view.get("reachable") is not True or view.get("setup") is not None:
      return False
    if self.live_catalog(view) is None:
      return False
    state = view.get("state")
    if (not isinstance(state, dict) or type(state.get("cooking")) is not bool
        or type(state.get("keep_warm")) is not bool or not isinstance(state.get("mode"), str)):
      return False
    try:
      stamp = datetime.fromisoformat(state["updated_at"])
      if stamp.tzinfo is None:
        return False
      age = time.time() - stamp.timestamp()
      return -5 <= age <= self.config.state_max_age
    except (ValueError, TypeError, KeyError, OverflowError):
      return False

  def description(self):
    caps = [{"type": ON, "retrievable": True, "reportable": True}]
    modes = self.available_programs()
    if modes:
      caps.append({"type": MODE, "retrievable": True, "reportable": True,
                   "parameters": {"instance": "program", "modes": [{"value": mode} for mode in modes]}})
    value = {
      "id": self.config.device_id, "name": self.config.name, "type": "devices.types.cooking.multicooker",
      "status_info": {"reportable": True}, "capabilities": caps, "properties": [],
      "device_info": {"manufacturer": "Xiaomi", "model": self.model or "miocooker"},
    }
    return value

  def states(self, view):
    state = view["state"]
    on = state["cooking"] or state["keep_warm"] or state["mode"] in BUSY
    caps = [capability(ON, "on", on)]
    mode = None
    if on:
      if not view.get("hold_running") and state.get("target") is None:
        mode = next((name for name, profile in self.available_programs().items() if profile == state.get("program")), None)
    elif self.selected_until > time.monotonic() and self.selected in self.available_programs():
      mode = self.selected
    if mode is not None:
      caps.append(capability(MODE, "program", mode))
    return caps

  async def snapshot(self):
    view = await self.view()
    online = self.online(view)
    state = {"id": self.config.device_id, "status": "online" if online else "offline"}
    if online:
      state["capabilities"] = self.states(view)
    return self.description(), state

  async def query(self, devices):
    view = await self.view() if any(d["id"] == self.config.device_id for d in devices) else None
    result = []
    for item in devices:
      code = ("DEVICE_NOT_FOUND" if item["id"] != self.config.device_id else
              "DEVICE_UNREACHABLE" if not self.online(view) else None)
      result.append({"id": item["id"], "error_code": code, "error_message": MESSAGES[code]} if code else
                    {"id": item["id"], "capabilities": self.states(view), "properties": []})
    return result

  @staticmethod
  def validate_actions(devices):
    """Structural validation completes before any device receives a command."""
    for item in devices:
      caps = item.get("capabilities")
      if not isinstance(caps, list) or not 1 <= len(caps) <= 16:
        raise ValueError("capabilities must be a non-empty array")
      for cap in caps:
        if (not isinstance(cap, dict) or not isinstance(cap.get("type"), str)
            or not isinstance(cap.get("state"), dict) or not isinstance(cap["state"].get("instance"), str)
            or "value" not in cap["state"]):
          raise ValueError("Malformed capability")

  async def action(self, request_id, devices, *, authorized=lambda: True):
    self.validate_actions(devices)
    # Includes lock wait, GET and POST, leaving network time within Yandex's 3s limit.
    deadline = time.monotonic() + self.config.action_timeout - 0.05
    try:
      async with asyncio.timeout(self.config.action_timeout):
        async with self.lock:
          if not authorized():
            raise AuthorizationRevoked()
          claimed, previous = self.journal.claim(request_id, devices)
          if claimed == "conflict":
            return [answer(item, "INVALID_ACTION") for item in devices]
          if claimed == "previous":
            return previous or [answer(item, "HUMAN_INVOLVEMENT_NEEDED") for item in devices]
          result = []
          for item in devices:
            if item["id"] != self.config.device_id:
              result.append(answer(item, "DEVICE_NOT_FOUND"))
              continue
            code = await self._action(item, deadline, authorized)
            result.append(answer(item, code))
          self.journal.finish(request_id, result)
          return result
    except TimeoutError:
      # The pending journal row and uncertainty survive cancellation or restart.
      return [answer(item, "DEVICE_UNREACHABLE") for item in devices]

  async def _action(self, item, deadline, authorized):
    values = {}
    for cap in item["capabilities"]:
      key = cap["type"], cap["state"]["instance"]
      if key in values or key not in ((ON, "on"), (MODE, "program")):
        return "INVALID_ACTION"
      if set(cap["state"]) - {"instance", "value"}:
        return "INVALID_ACTION"
      value = cap["state"]["value"]
      if (key == (ON, "on") and type(value) is not bool) or (key == (MODE, "program") and not isinstance(value, str)):
        return "INVALID_VALUE"
      values[key] = value
    power, program = values.get((ON, "on")), values.get((MODE, "program"))
    if power is False and program is not None:
      return "INVALID_ACTION"
    if power is True and not self.config.allow_start:
      return "REMOTE_CONTROL_DISABLED"
    if power is True and self.journal.get("uncertain", False):
      return "HUMAN_INVOLVEMENT_NEEDED"
    view = await self.view()
    if not authorized():
      raise AuthorizationRevoked()
    if not self.online(view):
      return "DEVICE_UNREACHABLE"
    offered = self.available_programs()
    if program is not None and program not in offered:
      return "INVALID_VALUE"
    if power is not False:
      state = view["state"]
      if state["cooking"] or state["keep_warm"] or state["mode"] in BUSY:
        return "DEVICE_BUSY"
      if state["mode"] not in IDLE:
        return "NOT_SUPPORTED_IN_CURRENT_MODE"
    chosen = program or (self.selected if self.selected_until > time.monotonic() else None)
    if power is True and chosen not in offered:
      return "HUMAN_INVOLVEMENT_NEEDED"
    if power is None:
      self.selected, self.selected_until = program, time.monotonic() + self.config.selection_ttl
      return None
    if type(view.get("guarded_commands")) is not int or view["guarded_commands"] != 1:
      return "NOT_SUPPORTED_IN_CURRENT_MODE"
    remaining = deadline - time.monotonic()
    if remaining <= 0.05:
      return "DEVICE_UNREACHABLE"
    command = {"action": "start" if power else "stop", "guard": {"expires_at": time.time() + remaining - 0.02}}
    if power:
      profile = offered[chosen]
      command["profile"] = profile
      if self.catalog[profile]["warm_after"]:
        command["auto_keep_warm"] = False
    self.reset_selection()
    self.journal.put("uncertain", True)
    try:
      await self.bridge.command(command, timeout=remaining)
    except BridgeError as error:
      # Definite precondition refusals did not send a command. An uncertain stop
      # never clears a previous uncertain start.
      if power and error.code in {"DEVICE_BUSY", "NOT_SUPPORTED_IN_CURRENT_MODE", "INVALID_VALUE"}:
        self.journal.put("uncertain", False)
      return error.code
    self.journal.put("uncertain", False)
    return None
