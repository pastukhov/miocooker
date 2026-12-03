# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""JSON state published for Home Assistant and MQTT scripts."""

from datetime import datetime, timedelta

from . import labels, profiles
from .cooker import Cooker, CookerStatus


async def current_temperature(cooker: Cooker, status: CookerStatus) -> int | None:
  """The bottom temperature: `temp` while idle, the readings in `custom` while
  busy, and the last value of the recorded curve on cookers that report neither."""
  if status.temperature is not None:
    return status.temperature
  live = status.live_temperatures
  if live is not None:
    return live[0]
  history = await cooker.temperature_history()
  return history[-1] if history else None


async def read_status(cooker: Cooker) -> tuple[CookerStatus, int | None]:
  """Read the cooker and its temperature."""
  status = await cooker.status()
  return status, await current_temperature(cooker, status)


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


def scheduled_start(status: CookerStatus, now: datetime) -> tuple[int, str] | None:
  """Minutes until a scheduled start and the time of day the dish is then ready.

  The start comes when the duration of the program is left before the ready
  time. A time of day that has passed is the next day's, on the cooker as in
  the app, except a start that has just gone by, which counts as due.
  """
  ready = status.ready_minute
  if ready is None:
    return None
  wait = (ready - status.duration) % profiles.MINUTES_A_DAY - (now.hour * 60 + now.minute)
  if wait < -1:
    wait += profiles.MINUTES_A_DAY
  return max(wait, 0), f"{ready // 60:02d}:{ready % 60:02d}"


def state_payload(status: CookerStatus, *, temperature: int | None, language: str,
                  now: datetime, target: int | None = None) -> dict:
  """Build the state document; `temperature` is the bottom temperature while busy.

  The cooker reports one `t_func` counter: minutes left while cooking and
  minutes since it finished while keeping warm. While it waits for a scheduled
  start it is the minute of the day the schedule was set, which is no countdown,
  so `delay` is counted from the ready time the cooker was given. `target` is
  the water temperature of a hold the bridge started.
  """
  program = status.program
  cooking = status.mode in labels.ACTIVE_MODES
  keeping_warm = status.mode in labels.KEEP_WARM_MODES
  scheduled = scheduled_start(status, now) if status.mode == "precook" else None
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
    "target": target if cooking else None,
    "remaining": status.remaining if cooking and scheduled is None else None,
    "keep_warm_minutes": status.remaining if keeping_warm else None,
    "duration": status.duration,
    "delay": scheduled[0] if scheduled else None,
    "ready_time": scheduled[1] if scheduled else None,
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
