# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""chunmi.cooker commands over miIO and decoding of its status word."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from . import profiles
from .protocol import PORT, RECOVERABLE_ERRORS, MiioClient, MiioDeviceError

PROPS = ("func", "menu", "stage", "temp", "t_func", "t_precook", "t_cook",
         "setting", "delay", "version", "favorite", "custom")
STOP_METHODS = ("end02", "end")
FINISHED_STAGES = frozenset({16, 17, 18})
INFO_FIELDS = ("model", "firmware_version", "hardware_version", "mac", "serial_number")


def _int(value: Any) -> int | None:
  try:
    return int(str(value), 10)
  except ValueError:
    return None


def _hex(value: str, start: int, stop: int) -> int | None:
  try:
    return int(value[start:stop], 16)
  except ValueError:
    return None


@dataclass(frozen=True)
class CookerStatus:
  """The twelve `get_prop all` values of a cooker.

  `temp` carries the bottom temperature while idle (for example "29") and a
  time of day while the cooker is busy ("031e0b23031e" on some firmwares).
  """
  mode: str
  menu: str
  stage: str | None
  temp: str
  remaining: int
  precook: int
  duration: int
  setting: str
  delay: str
  version: str
  favorite: str
  custom: str

  @classmethod
  def from_values(cls, values: list) -> "CookerStatus":
    if not isinstance(values, list) or not values:
      raise ValueError("Unexpected get_prop reply")
    values = ["" if value is None else value for value in values[:len(PROPS)]]
    values += [""] * (len(PROPS) - len(values))
    raw = dict(zip(PROPS, values, strict=True))
    for key in ("t_func", "t_precook", "t_cook"):
      value = _int(raw[key])
      if value is None:
        raise ValueError(f"Invalid {key} value {raw[key]!r}")
      raw[key] = value
    return cls(
      mode=str(raw["func"]), menu=str(raw["menu"]).zfill(4),
      stage=str(raw["stage"]) if len(str(raw["stage"])) == 10 else None,
      temp=str(raw["temp"]), remaining=raw["t_func"], precook=raw["t_precook"],
      duration=raw["t_cook"], setting=str(raw["setting"]), delay=str(raw["delay"]),
      version=str(raw["version"]), favorite=str(raw["favorite"]).zfill(4), custom=str(raw["custom"]),
    )

  @property
  def program(self) -> profiles.Program | None:
    return profiles.program_for_menu(self.menu)

  @property
  def stage_state(self) -> int | None:
    return _hex(self.stage, 0, 2) if self.stage else None

  @property
  def temperature(self) -> int | None:
    """Bottom temperature while idle."""
    return int(self.temp) if len(self.temp) == 2 and self.temp.isdigit() else None

  @property
  def start_time(self) -> str | None:
    """Cooking start as HH:MM while the cooker is busy."""
    if len(self.temp) < 8:
      return None
    hour, minute = _hex(self.temp, 4, 6), _hex(self.temp, 6, 8)
    if hour is None or minute is None or hour > 23 or minute > 59:
      return None
    return f"{hour:02d}:{minute:02d}"

  @property
  def ready_minute(self) -> int | None:
    """The minute of the day the dish is to be ready while a start is scheduled, if any.

    While the cooker waits for that start (`precook`) `t_precook` is the time
    of day to be ready, not a countdown, and `t_func` the minute of the day
    the schedule was set. Some cookers count a day more for tomorrow.
    """
    if self.mode != "precook" or not 0 <= self.precook < 2 * profiles.MINUTES_A_DAY:
      return None
    return self.precook % profiles.MINUTES_A_DAY

  @property
  def live_temperatures(self) -> tuple[int, int] | None:
    """The bottom sensor and a second sensor, as reported while the cooker works.

    `temp` carries times then; the two readings in °C are the last two bytes of
    `custom`, the bottom one first, the same value `temp` shows while idle.
    """
    try:
      raw = bytes.fromhex(self.custom)
    except ValueError:
      return None
    return (raw[14], raw[15]) if len(raw) == 16 else None

  @property
  def hardware_version(self) -> int | None:
    return _hex(self.version, 0, 4)

  @property
  def firmware_version(self) -> int | None:
    return _hex(self.version, 4, 8)

  @property
  def finished(self) -> bool:
    return self.stage_state in FINISHED_STAGES


class Cooker:
  """Async client for one cooker addressed by IP and token."""

  def __init__(self, host: str, token: str, *, model: str | None = None,
               timeout: float = 5.0, retries: int = 2, port: int = PORT):
    self.client = MiioClient(host, token, port=port, timeout=timeout, retries=retries)
    self.model = model if model in profiles.SUPPORTED_MODELS else None

  @property
  def group(self) -> str:
    return profiles.group_for_model(self.model)

  async def info(self, *, timeout: float | None = None) -> dict[str, Any]:
    """Read `miio.info`; the model is remembered for profile selection.

    Cookers answer this slowly or not at all while busy, so `timeout` bounds
    a single attempt for callers that treat the answer as optional.
    """
    saved = self.client.timeout, self.client.retries
    if timeout is not None:
      self.client.timeout, self.client.retries = timeout, 0
    try:
      result = await self.client.send("miio.info")
    finally:
      self.client.timeout, self.client.retries = saved
    if not isinstance(result, dict):
      raise ValueError("Unexpected miio.info reply")
    self.model = result.get("model") or self.model
    return {key: result[key] for key in INFO_FIELDS if key in result}

  async def status(self) -> CookerStatus:
    return CookerStatus.from_values(await self.client.send("get_prop", ["all"]))

  async def temperature_history(self) -> tuple[int, ...]:
    """Temperatures recorded about every 10-15 seconds while cooking."""
    result = await self.client.send("get_temp_history")
    if not isinstance(result, list) or not result:
      return ()
    raw = str(result[0])
    if len(raw) % 2 or not all(c in "0123456789abcdefABCDEF" for c in raw):
      return ()
    return tuple(int(raw[i:i + 2], 16) for i in range(0, len(raw), 2))

  async def start(self, program: str, minutes: int | None = None, *, delay: int | None = None,
                  now: datetime | None = None, auto_keep_warm: bool | None = None,
                  retries: int | None = None) -> str:
    """Start a built-in program id, with another duration if given, or a raw profile.

    `delay` starts the program that many minutes from now instead, and
    `auto_keep_warm` has the cooker keep the dish warm after the program, or
    not; a program that may not is refused. Returns the profile sent, with
    its checksum computed afresh as the app does.
    """
    program = program.strip()
    if profiles.valid_profile_hex(program):
      profile = program.lower()
    else:
      profile = profiles.profile_hex(self.group, program.lower())
      if minutes is not None:
        profile = profiles.with_duration(profile, minutes)
    if auto_keep_warm is not None:
      profile = profiles.with_keep_warm(profile, auto_keep_warm)  # refuses a program that may not
    if delay is not None:
      profile = profiles.with_delay(profile, delay, now or datetime.now())
    profile = profiles.sealed(profile)
    options = {} if retries is None else {"retries": retries}
    await self.client.send("set_start", [profile], **options)
    return profile

  async def hold(self, target: int, minutes: int, *, retries: int | None = None) -> str:
    """Keep the bottom sensor near `target` °C for `minutes`; the cooker ends by itself."""
    profile = profiles.hold_profile(self.group, target, minutes)
    options = {} if retries is None else {"retries": retries}
    await self.client.send("set_start", [profile], **options)
    return profile

  async def stop(self, *, retries: int | None = None) -> str:
    """Stop cooking; `end02` needs firmware 22 or newer, older ones take `end`."""
    for method in STOP_METHODS:
      try:
        options = {} if retries is None else {"retries": retries}
        await self.client.send("set_func", [method], **options)
        return method
      except MiioDeviceError as error:
        if error.code in RECOVERABLE_ERRORS or method == STOP_METHODS[-1]:
          raise
    raise RuntimeError("unreachable")

  async def raw(self, method: str, params: list | None = None) -> Any:
    return await self.client.send(method, params)

  def close(self):
    self.client.close()


def cooker_from_config(config) -> Cooker:
  """Build the client from a configuration.

  The address and token may be absent when the configuration only carries the
  Xiaomi account; every command that talks to the cooker needs them.
  """
  if not config.cooker_token:
    raise ValueError("No cooker token: run `miocooker login`, open the web page or set cooker.token")
  if not config.cooker_ip:
    raise ValueError(
      "No cooker address: set cooker.ip, or sign in again with the cooker on "
      "(`miocooker login` or the web page)"
    )
  return Cooker(
    config.cooker_ip, config.cooker_token, model=config.cooker_model,
    timeout=config.request_timeout, retries=config.retries,
  )
