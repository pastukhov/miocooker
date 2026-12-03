# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""JSON state published for Home Assistant and MQTT scripts."""

from datetime import datetime, timedelta

from . import labels
from .cooker import Cooker, CookerStatus


async def read_status(cooker: Cooker) -> tuple[CookerStatus, int | None]:
  """Read the cooker and its temperature.

  While the cooker is busy `temp` carries times, so the temperature comes from
  the last value of the recorded curve instead.
  """
  status = await cooker.status()
  temperature = status.temperature
  if temperature is None:
    history = await cooker.temperature_history()
    temperature = history[-1] if history else None
  return status, temperature


async def read_state(cooker: Cooker, language: str) -> dict:
  """Read the cooker and build its state document."""
  status, temperature = await read_status(cooker)
  return state_payload(
    status, temperature=temperature, language=language, now=datetime.now().astimezone(),
  )


def started_at(status: CookerStatus, now: datetime) -> str | None:
  """Resolve the cooker's HH:MM start to the most recent past local time."""
  if status.start_time is None:
    return None
  hour, minute = map(int, status.start_time.split(":"))
  started = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
  if started > now:
    started -= timedelta(days=1)
  return started.isoformat(timespec="seconds")


def state_payload(status: CookerStatus, *, temperature: int | None, language: str,
                  now: datetime) -> dict:
  """Build the state document; `temperature` comes from the temp history while busy.

  The cooker reports one `t_func` counter: minutes left while cooking and
  minutes since it finished while keeping warm.
  """
  program = status.program
  cooking = status.mode in labels.ACTIVE_MODES
  keeping_warm = status.mode in labels.KEEP_WARM_MODES
  return {
    "mode": status.mode,
    "mode_label": labels.mode_label(status.mode, language),
    "menu": status.menu,
    "program": program.id if program else None,
    "program_label": (program.name_ru if language == "ru" else program.name) if program else None,
    "stage": status.stage,
    "stage_state": status.stage_state,
    "stage_label": labels.stage_label(status.stage_state, language),
    "temperature": temperature if temperature is not None else status.temperature,
    "remaining": status.remaining if cooking else None,
    "keep_warm_minutes": status.remaining if keeping_warm else None,
    "duration": status.duration,
    "delay": status.cooking_delayed if not keeping_warm else None,
    "start_time": status.start_time,
    "started_at": started_at(status, now),
    "cooking": cooking,
    "keep_warm": keeping_warm,
    "finished": status.finished,
    "updated_at": now.isoformat(timespec="seconds"),
  }


def changed(previous: dict | None, current: dict) -> bool:
  """Compare two state documents ignoring the update stamp."""
  if previous is None:
    return True
  strip = lambda state: {key: value for key, value in state.items() if key != "updated_at"}
  return strip(previous) != strip(current)
