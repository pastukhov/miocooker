# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""The cooker-to-MQTT bridge: polls the cooker and runs queued commands."""

import asyncio
import json
import logging
from datetime import datetime
from time import monotonic

from . import profiles
from .config import Config, Topics
from .cooker import Cooker, CookerStatus
from .home_assistant import discovery
from .mqtt import Broker, PublishError
from .protocol import MiioError, arp_mac, normalize_mac
from .state import changed, state_payload
from .web import serve

LOG = logging.getLogger(__name__)

FAILURES_BEFORE_OFFLINE = 3
COMMAND_MAX_AGE = 30.0
INFO_RETRY_INTERVAL = 600.0


class Bridge:
  """One cooker served on one MQTT connection."""

  def __init__(self, config: Config, cooker: Cooker):
    self.config = config
    self.cooker = cooker
    self.topics = Topics(f"{config.prefix}cooker", config.discovery_prefix)
    self._previous = None
    self._latest = None
    self._reachable = None
    self._turn = asyncio.Lock()
    self._info = {}
    self._info_tried = 0.0
    self._device_id = ""
    self._discovery = None

  @property
  def state(self) -> dict | None:
    """The state of the last successful poll, for the web interface."""
    return self._latest

  @property
  def reachable(self) -> bool | None:
    """None until the cooker was asked the first time."""
    return self._reachable

  async def _publish_state(self, broker: Broker, status: CookerStatus) -> dict:
    temperature = None
    if status.temperature is None:
      # While the cooker is busy `temp` carries times, so read the curve instead.
      history = await self.cooker.temperature_history()
      temperature = history[-1] if history else None
    payload = state_payload(
      status, temperature=temperature, language=self.config.language, now=datetime.now().astimezone(),
    )
    self._latest = payload
    if changed(self._previous, payload):
      await broker.publish(self.topics.state, payload, retain=True)
      self._previous = payload
    return payload

  async def _set_reachable(self, broker: Broker, value: bool) -> None:
    """Announce reachability on every change so Home Assistant can follow it."""
    if self._reachable is value:
      return
    await broker.publish(self.topics.reachable, "online" if value else "offline", retain=True)
    self._reachable = value

  async def _read_info(self) -> dict:
    """One short attempt; cookers often skip `miio.info` while busy."""
    self._info_tried = monotonic()
    try:
      return await self.cooker.info(timeout=min(3.0, self.config.request_timeout))
    except (MiioError, OSError, ValueError) as error:
      LOG.info("Cooker info unavailable (%s); using the configured model and address", type(error).__name__)
      return {}

  def _discovery_message(self):
    if not self.config.home_assistant:
      return None
    info = self._info
    topic, payload = discovery(
      self.topics, device_id=self._device_id, name=self.config.name, model=self.cooker.model,
      hw_version=str(info["hardware_version"]) if info.get("hardware_version") else None,
      sw_version=str(info["firmware_version"]) if info.get("firmware_version") else None,
      group=profiles.group_for_model(self.cooker.model), language=self.config.language,
    )
    return topic, json.dumps(payload, separators=(",", ":"), ensure_ascii=False)

  async def _refresh_info(self, broker: Broker) -> None:
    """Retry `miio.info` now and then until the model and versions are known."""
    if "model" in self._info and "firmware_version" in self._info:
      return
    if monotonic() - self._info_tried < INFO_RETRY_INTERVAL:
      return
    info = await self._read_info()
    if not info:
      return
    self._info.update(info)
    message = self._discovery_message()
    if message is not None and message != self._discovery:
      await broker.publish(*message, retain=True)
      broker.discovery_message = self._discovery = message
    LOG.info("Cooker identified as %s (firmware %s)", self.cooker.model, self._info.get("firmware_version"))

  async def _identify(self) -> str:
    """Name the device by MAC so it keeps its identity across address changes.

    The address comes from `miio.info`, the configuration or the ARP table.
    """
    self._info = await self._read_info()
    mac = normalize_mac(self._info.get("mac")) or self.config.cooker_mac
    if mac is None:
      mac = (arp_mac(self.config.cooker_ip) or b"").hex() or None
    if mac is None:
      # One exchange with the cooker teaches the ARP table its address.
      try:
        await self.cooker.client.handshake()
      except (MiioError, OSError) as error:
        raise ValueError(
          "The cooker is offline and cooker.mac is not configured; "
          "set the MAC so the Home Assistant device keeps its identity"
        ) from error
      mac = (arp_mac(self.config.cooker_ip) or b"").hex() or None
    return "miocooker_" + (mac or self.config.cooker_ip)

  async def run(self) -> bool:
    """Connect to MQTT, announce the device and serve until cancelled."""
    self._device_id = await self._identify()
    self._discovery = self._discovery_message()
    broker = Broker(self.config, self.topics, self._discovery)
    await broker.start()
    try:
      await broker.wait_ready()
      LOG.info("Serving %s (%s) on %s", self.config.cooker_ip, self.cooker.model or "unknown model", self.topics.base)
      async with asyncio.TaskGroup() as tasks:
        tasks.create_task(self._poll(broker))
        tasks.create_task(self._commands(broker))
        if self.config.web_enabled:
          tasks.create_task(serve(self, broker, self.config))
    finally:
      self.cooker.close()
      await broker.stop()

  def _interval(self, status: CookerStatus) -> float:
    """Idle cookers change slowly, so they are polled less often."""
    return self.config.idle_poll_interval if status.mode == "waiting" else self.config.poll_interval

  async def _poll(self, broker: Broker) -> None:
    failures = 0
    while True:
      interval = self.config.poll_interval
      try:
        status = await self.cooker.status()
        failures = 0
        await self._set_reachable(broker, True)
        await self._publish_state(broker, status)
        await self._refresh_info(broker)
        interval = self._interval(status)
      except (MiioError, OSError, ValueError) as error:
        failures += 1
        LOG.warning("Cooker poll failed (%s): %s", type(error).__name__, error)
        if failures >= FAILURES_BEFORE_OFFLINE:
          try:
            await self._set_reachable(broker, False)
          except PublishError:
            pass
      except PublishError as error:
        LOG.warning("%s", error)
      await asyncio.sleep(interval)

  async def _commands(self, broker: Broker) -> None:
    while True:
      received, payload = await broker.commands.get()
      if monotonic() - received > COMMAND_MAX_AGE:
        LOG.warning("Dropping a command that waited too long in the queue")
        continue
      await self.run_command(broker, payload)

  async def run_command(self, broker: Broker, payload: bytes) -> dict:
    """Run one command to its result and publish it; MQTT and the web take turns."""
    async with self._turn:
      result = await self._execute(broker, payload)
    try:
      await broker.publish(self.topics.result, result)
    except PublishError as error:
      LOG.warning("%s", error)
    return result

  async def _refresh(self, broker: Broker) -> dict | None:
    """Publish a fresh state; a command still counts as done if this refresh fails."""
    try:
      return await self._publish_state(broker, await self.cooker.status())
    except (MiioError, OSError, ValueError, PublishError) as error:
      LOG.warning("State refresh after a command failed (%s): %s", type(error).__name__, error)
      return None

  async def _execute(self, broker: Broker, payload: bytes) -> dict:
    result = {"request_id": None, "action": None, "ok": False, "error": None, "state": None}
    try:
      try:
        command = json.loads(payload)
      except ValueError:
        raise ValueError("A command must be JSON") from None
      if not isinstance(command, dict):
        raise ValueError("A command must be a JSON object")
      action = result["action"] = command.get("action")
      result["request_id"] = command.get("request_id")
      if action == "start":
        profile = command.get("profile") or command.get("profile_hex")
        if not isinstance(profile, str) or not profile:
          raise ValueError("start needs a program id in 'profile' or a hex profile in 'profile_hex'")
        if profiles.valid_profile_hex(profile) and not self.config.allow_raw:
          raise ValueError("Starting a raw profile needs allow_raw = true")
        minutes = command.get("minutes")
        if minutes is not None and (not isinstance(minutes, int) or isinstance(minutes, bool)):
          raise ValueError("'minutes' must be a whole number of minutes")
        sent = await self.cooker.start(profile, minutes)
        result["profile"] = sent
        result["program"] = profile.lower() if profile.lower() in profiles.PROGRAMS else None
        if minutes is not None:
          result["minutes"] = minutes
      elif action == "stop":
        await self.cooker.stop()
      elif action == "status":
        pass
      elif action == "raw":
        if not self.config.allow_raw:
          raise ValueError("raw commands are disabled; set allow_raw = true")
        method, params = command.get("method"), command.get("params", [])
        if not isinstance(method, str) or not method or not isinstance(params, list):
          raise ValueError("raw needs a 'method' string and a 'params' list")
        result["result"] = await self.cooker.raw(method, params)
      else:
        raise ValueError(f"Unknown action {action!r}")
      result["state"] = await self._refresh(broker)
      result["ok"] = True
    except (MiioError, OSError, ValueError) as error:
      result["error"] = str(error)
      LOG.warning("Command failed (%s): %s", type(error).__name__, error)
    return result
