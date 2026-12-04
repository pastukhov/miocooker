# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""Blocking wrapper for plain scripts that do not run an event loop."""

import asyncio
from pathlib import Path

from . import profiles
from .config import Config, load_config
from .cooker import Cooker, CookerStatus, cooker_from_config
from .protocol import MiioDeviceError, MiioError, MiioTokenError
from .state import read_state

__all__ = [
  "connect", "SyncCooker", "Cooker", "CookerStatus", "cooker_from_config", "Config", "profiles", "read_state",
  "MiioError", "MiioDeviceError", "MiioTokenError",
]


def connect(host: str | None = None, token: str | None = None, *,
            config: Path | Config | None = None) -> "SyncCooker":
  """Open a cooker by address and token, or take them from a configuration.

  The configuration may name the token and address directly or carry the
  device store written by `miocooker login`.
  """
  if isinstance(config, Path):
    config = load_config(config)
  if host is None or token is None:
    if config is None:
      raise ValueError("Pass host and token, or a configuration with [cooker]")
    cooker_from_config(config)  # explains what is missing
    host = host or config.cooker_ip
    token = token or config.cooker_token
  return SyncCooker(host, token, model=config.cooker_model if config else None)


class SyncCooker:
  """Every call opens the UDP socket afresh, so calls work in any script.

  The asyncio :class:`miocooker.Cooker` is the better choice inside loops.
  """

  def __init__(self, host: str, token: str, *, model: str | None = None,
               timeout: float = 5.0, retries: int = 2):
    self.host, self.token, self.model = host, token, model
    self.timeout, self.retries = timeout, retries

  def _run(self, call):
    async def runner():
      cooker = Cooker(self.host, self.token, model=self.model, timeout=self.timeout, retries=self.retries)
      try:
        return await call(cooker)
      finally:
        cooker.close()

    return asyncio.run(runner())

  def info(self) -> dict:
    return self._run(lambda cooker: cooker.info())

  def status(self) -> CookerStatus:
    return self._run(lambda cooker: cooker.status())

  def state(self, language: str = "ru") -> dict:
    """Status with labels, start time and history temperature, as published to MQTT."""
    return self._run(lambda cooker: read_state(cooker, language))

  def temperature_history(self) -> tuple[int, ...]:
    return self._run(lambda cooker: cooker.temperature_history())

  def start(self, program: str, minutes: int | None = None, *, delay: int | None = None,
            auto_keep_warm: bool | None = None) -> str:
    """Start a built-in program id (`kuaizhu`, `cake`, ...), optionally with another
    duration, that many minutes from now, or keeping the dish warm afterwards or not,
    or a hex profile."""
    return self._run(lambda cooker: cooker.start(program, minutes, delay=delay, auto_keep_warm=auto_keep_warm))

  def hold(self, target: int, minutes: int) -> str:
    """Keep the bottom sensor near `target` °C for `minutes`; the cooker ends by itself."""
    return self._run(lambda cooker: cooker.hold(target, minutes))

  def stop(self) -> str:
    return self._run(lambda cooker: cooker.stop())

  def raw(self, method: str, params: list | None = None):
    return self._run(lambda cooker: cooker.raw(method, params))

  def programs(self) -> list[str]:
    return list(profiles.PROFILES[profiles.group_for_model(self.model)])
