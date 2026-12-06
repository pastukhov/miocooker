# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""The cooker-to-MQTT bridge: polls the cooker and runs queued commands."""

import asyncio
import json
import logging
from datetime import datetime
from time import monotonic, time

from . import labels, profiles, settings
from .config import Config, Topics
from .cooker import Cooker, CookerStatus
from .home_assistant import discovery
from .mqtt import Broker, PublishError
from .protocol import MiioError, arp_mac, normalize_mac
from .setup import Setup
from .state import changed, current_temperature, state_payload
from .web import command_guard_deadline, serve

LOG = logging.getLogger(__name__)

FAILURES_BEFORE_OFFLINE = 3
COMMAND_MAX_AGE = 30.0
INFO_RETRY_INTERVAL = 600.0
SETUP_GRACE = 4.0  # seconds the page keeps saying what was found before the gateway starts again
IDLE_MODES = frozenset({"waiting", "finish", "finisha", "cancel"})


class GuardRefused(ValueError):
  """A machine-readable refusal for a guarded remote command."""

  def __init__(self, code: str, message: str):
    super().__init__(message)
    self.code = code


class Restart(Exception):
  """Ends the bridge so that it starts again: the sign-in from the page found a cooker."""


class Bridge:
  """One cooker served on one MQTT connection, or the page that signs in to find one."""

  def __init__(self, config: Config, cooker: Cooker | None):
    self.config = config
    self.cooker = cooker
    # Without a cooker the page offers the sign-in to Xiaomi Home instead of controls.
    self.setup = None if cooker is not None else Setup(config)
    self.topics = Topics(f"{config.prefix}cooker", config.discovery_prefix)
    self._previous = None
    self._latest = None
    self._reachable = None
    self._turn = asyncio.Lock()
    self._info = {}
    self._info_tried = 0.0
    self._device_id = ""
    self._discovery = None
    self._hold = None
    self._recipe = None
    self.settings = settings.load(config.settings_path)

  @property
  def state(self) -> dict | None:
    """The state of the last successful poll, for the web interface."""
    return self._latest

  @property
  def reachable(self) -> bool | None:
    """None until the cooker was asked the first time."""
    return self._reachable

  @property
  def auto_keep_warm(self) -> bool:
    """The saved setting: whether the programs that may keep the dish warm do so."""
    return self.settings["auto_keep_warm"]

  @property
  def hold(self) -> dict | None:
    """The constant-temperature hold started here, while the cooker runs it."""
    return self._hold

  async def _publish_state(self, broker: Broker, status: CookerStatus) -> dict:
    if self._hold is not None and (
      status.mode not in labels.ACTIVE_MODES or status.menu != profiles.PROGRAMS[profiles.HOLD_PROGRAM].menu
    ):
      self._hold = None  # the cooker ended the hold by itself, or another program runs
    payload = state_payload(
      status, temperature=await current_temperature(self.cooker, status),
      target=self._hold["temperature"] if self._hold else None,
      language=self.config.language, now=datetime.now().astimezone(),
    )
    if self._recipe in profiles.COOKING_PRESETS and payload["program"] == "cooking" and payload["cooking"]:
      program = profiles.PROGRAMS[self._recipe]
      payload.update(program=program.id, program_label=program.name_ru if self.config.language == "ru" else program.name)
    else:
      self._recipe = None
    payload["auto_keep_warm"] = self.auto_keep_warm
    self._latest = payload
    if changed(self._previous, payload):
      await broker.publish(self.topics.state, payload, retain=True)
      self._previous = payload
    return payload

  async def _republish_state(self, broker: Broker) -> None:
    """Publish the last state with the settings of now; the cooker is not asked."""
    if self._latest is None:
      return
    payload = {**self._latest, "auto_keep_warm": self.auto_keep_warm}
    self._latest = payload
    if changed(self._previous, payload):
      try:
        await broker.publish(self.topics.state, payload, retain=True)
        self._previous = payload
      except PublishError as error:
        LOG.warning("%s", error)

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
    """Connect to MQTT, announce the device and serve until cancelled.

    Without a cooker: serve the page for the sign-in and end once it found one,
    so that the gateway starts again with it.
    """
    if self.cooker is None:
      return await self._setup()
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

  async def _setup(self) -> bool:
    """Serve the page and sign in from it; end as soon as a cooker was found."""
    LOG.info("No cooker configured: sign in from the web page")
    try:
      async with asyncio.TaskGroup() as tasks:
        tasks.create_task(self._sign_in())
        if self.config.web_enabled:
          tasks.create_task(serve(self, None, self.config))
    except* Restart:
      pass  # the page has been told; the restart policy of the gateway brings it up with the cooker
    return True

  async def _sign_in(self) -> None:
    record = await self.setup.rounds()
    await asyncio.sleep(SETUP_GRACE)
    LOG.info("Cooker saved as %s; starting again", record.get("name"))
    raise Restart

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
    try:
      command = json.loads(payload)
    except (ValueError, RecursionError):
      command = None  # The existing command parser returns the normal error.
    if isinstance(command, dict) and "guard" in command:
      return await self._run_guarded(broker, command)
    async with self._turn:
      result = await self._execute(broker, payload)
    try:
      await broker.publish(self.topics.result, result)
    except PublishError as error:
      LOG.warning("%s", error)
    return result

  async def _run_guarded(self, broker: Broker, command: dict) -> dict:
    """Check and send within a deadline, including time queued for the lock.

    A missing acknowledgement is ambiguous: no retry is attempted. Once the
    cooker acknowledges the command, a slow refresh or MQTT acknowledgement
    must not turn it into a failed command that a caller might retry.
    """
    result = {
      "request_id": command.get("request_id"), "action": command.get("action"),
      "ok": False, "error": None, "state": None,
    }
    try:
      deadline = command_guard_deadline(command)
      if deadline is None or deadline <= time():
        raise GuardRefused("DEVICE_UNREACHABLE", "Command expired before execution")
      if command["action"] == "start":
        offered = profiles.PROFILES[profiles.group_for_model(self.cooker.model)]
        if command["profile"] not in offered:
          raise ValueError("Program is not supported by this cooker")
        warmth = profiles.keep_warm_choice(
          offered[command["profile"]], command.get("auto_keep_warm"), self.auto_keep_warm,
        )
      elif command["action"] == "hold":
        temperature, minutes = command["temperature"], command["minutes"]
        low, high = self.config.water_targets
        if not profiles.holds(profiles.group_for_model(self.cooker.model)):
          raise GuardRefused("NOT_SUPPORTED_IN_CURRENT_MODE", "Model does not support sous-vide")
        if not low <= temperature <= high or not profiles.HOLD_MINUTES[0] <= minutes <= profiles.HOLD_MINUTES[1]:
          raise ValueError("Sous-vide settings outside supported range")
        sensor = self.config.hold_band(temperature)
      async with asyncio.timeout(deadline - time()):
        async with self._turn:
          if deadline <= time():
            raise GuardRefused("DEVICE_UNREACHABLE", "Command expired while queued")
          if command["action"] in ("start", "hold"):
            status = await self.cooker.status()
            if status.mode not in IDLE_MODES:
              code = (
                "DEVICE_BUSY" if status.mode in labels.ACTIVE_MODES | labels.KEEP_WARM_MODES
                else "NOT_SUPPORTED_IN_CURRENT_MODE"
              )
              raise GuardRefused(code, "Cooker is not idle")
            if deadline <= time():
              raise GuardRefused("DEVICE_UNREACHABLE", "Command expired during state check")
            if command["action"] == "hold":
              result["profile"] = await self.cooker.hold(sensor, minutes, retries=0)
              self._hold = {"temperature": temperature, "minutes": minutes}
              result.update(self._hold)
            else:
              result["profile"] = await self.cooker.start(
                command["profile"], auto_keep_warm=warmth, retries=0,
              )
              self._hold = None
              self._recipe = command["profile"]
              result["program"] = command["profile"]
              if warmth is not None:
                result["auto_keep_warm"] = warmth
          else:
            await self.cooker.stop(retries=0)
          result["ok"] = True  # Acknowledged, even if the remaining refresh times out.
          result["state"] = await self._refresh(broker)
        try:
          await broker.publish(self.topics.result, result)
        except PublishError as error:
          LOG.warning("%s", error)
    except (TimeoutError, MiioError, OSError) as error:
      if not result["ok"]:
        result.update(error="Cooker command could not be confirmed", error_code="DEVICE_UNREACHABLE")
      LOG.warning("Guarded command interrupted (%s)", type(error).__name__)
    except ValueError as error:
      result.update(error=str(error), error_code=getattr(error, "code", "INVALID_VALUE"))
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
    started_hold = None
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
        delay = command.get("delay")
        if delay is not None and (not isinstance(delay, int) or isinstance(delay, bool)):
          raise ValueError("'delay' must be a whole number of minutes")
        asked = command.get("auto_keep_warm")
        if asked is not None and type(asked) is not bool:
          raise ValueError("'auto_keep_warm' must be true or false")
        # The saved setting decides where the program may keep warm; a value asked for is checked against it.
        auto_keep_warm = profiles.keep_warm_choice(
          profiles.named_profile(profiles.group_for_model(self.cooker.model), profile), asked, self.auto_keep_warm,
        )
        sent = await self.cooker.start(profile, minutes, delay=delay, auto_keep_warm=auto_keep_warm)
        self._hold = None  # the cooker was given another program; a refused start leaves a hold as it is
        self._recipe = profile.lower()
        result["profile"] = sent
        result["program"] = profile.lower() if profile.lower() in profiles.PROGRAMS else None
        if minutes is not None:
          result["minutes"] = minutes
        if delay is not None:
          result["delay"] = delay
        if auto_keep_warm is not None:
          result["auto_keep_warm"] = auto_keep_warm
      elif action == "settings":
        # What the gateway remembers between starts; whether to keep the dish warm is the one setting.
        if (set(command) - {"action", "auto_keep_warm", "request_id"}
            or type(command.get("auto_keep_warm")) is not bool):
          raise ValueError("settings takes 'auto_keep_warm' as true or false")
        try:
          settings.save(self.config.settings_path, {**self.settings, "auto_keep_warm": command["auto_keep_warm"]})
        except OSError as error:
          # The page shows this text: name the file, not the path of the gateway.
          raise ValueError(
            f"The setting cannot be saved to {self.config.settings_path.name} ({type(error).__name__})"
          ) from error
        self.settings["auto_keep_warm"] = command["auto_keep_warm"]
        result["auto_keep_warm"] = command["auto_keep_warm"]
        await self._republish_state(broker)
      elif action == "hold":
        target, minutes = command.get("temperature"), command.get("minutes")
        if type(target) is not int or type(minutes) is not int:
          raise ValueError("hold needs a whole-number 'temperature' in °C and 'minutes'")
        low, high = self.config.water_targets
        if not low <= target <= high:
          raise ValueError(f"The water temperature must be from {low} to {high} °C")
        # The water is what is asked for; the sensor reads below it in a hold.
        sensor = self.config.hold_band(target)
        result["profile"] = await self.cooker.hold(sensor, minutes)
        result.update(temperature=target, minutes=minutes, sensor_target=sensor)
        started_hold = {"temperature": target, "minutes": minutes}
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
      if action != "settings":
        # A setting is the gateway's own: the cooker is not asked for it, and an absent one
        # would only hold up the answer. Its state is the last one, sent again with the new setting.
        result["state"] = await self._refresh(broker)
      if started_hold is not None:
        # After the refresh: a cooker that has not switched over yet would read as idle.
        self._hold = started_hold
      result["ok"] = True
    except (MiioError, OSError, ValueError) as error:
      result["error"] = str(error)
      LOG.warning("Command failed (%s): %s", type(error).__name__, error)
    return result
