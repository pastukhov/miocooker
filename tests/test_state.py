# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
from datetime import datetime, timedelta, timezone

from miocooker.cooker import CookerStatus
from miocooker.state import changed, current_temperature, started_at, state_payload
from conftest import HOLD_RUNNING, KEEP_WARM, RUNNING, SCHEDULED, WAITING

NOW = datetime(2026, 12, 3, 13, 18, tzinfo=timezone(timedelta(hours=3)))
RAW_KEEP_WARM = CookerStatus.from_values(KEEP_WARM)
RAW_RUNNING = CookerStatus.from_values(RUNNING)
RAW_HOLD = CookerStatus.from_values(HOLD_RUNNING)
RAW_WAITING = CookerStatus.from_values(WAITING)
RAW_SCHEDULED = CookerStatus.from_values(SCHEDULED)


def test_keep_warm_state():
  state = state_payload(RAW_KEEP_WARM, temperature=None, language="ru", now=NOW)
  assert state["mode_label"] == "Автоподогрев"
  assert state["program_label"] == "Рис (обычный)"
  assert state["stage_label"] == "Готово"
  # t_func counts minutes since the meal was ready while keeping warm.
  assert state["remaining"] is None
  assert state["keep_warm_minutes"] == 114
  assert state["delay"] is None
  assert (state["cooking"], state["keep_warm"], state["finished"]) == (False, True, True)
  assert state["started_at"] == "2026-12-03T10:41:00+03:00"
  assert state["temperature"] is None


def test_running_state_uses_history_temperature():
  state = state_payload(RAW_RUNNING, temperature=57, language="en", now=NOW)
  assert state["mode_label"] == "Running"
  assert state["program_label"] == "Jingzhu"
  assert state["stage_label"] == "Gelatinization"
  assert (state["remaining"], state["temperature"], state["cooking"]) == (39, 57, True)
  assert state["keep_warm"] is False and state["target"] is None


async def test_temperature_while_busy_comes_from_custom():
  # `temp` carries a time while the cooker works; the readings in `custom` spare a request.
  class Cooker:
    def __init__(self):
      self.asked = 0

    async def temperature_history(self):
      self.asked += 1
      return (57, 58)

  cooker = Cooker()
  # The first reading is the bottom sensor: what `temp` shows while idle.
  assert await current_temperature(cooker, RAW_WAITING) == 22 and RAW_WAITING.live_temperatures[0] == 22
  assert await current_temperature(cooker, RAW_KEEP_WARM) == 64
  assert await current_temperature(cooker, RAW_RUNNING) == 83
  assert cooker.asked == 0
  # Without those readings the last value of the recorded curve stands in.
  brief = CookerStatus.from_values([*RUNNING[:11], "ffffffffffff011e"])
  assert await current_temperature(cooker, brief) == 58 and cooker.asked == 1


def test_target_names_the_hold():
  holding = state_payload(RAW_HOLD, temperature=60, language="ru", now=NOW, target=57)
  assert (holding["target"], holding["temperature"], holding["program"]) == (57, 60, "yoghurt")
  assert holding["stage_label"] == "Кипячение"  # the stage of the yoghurt program; the page leaves it out
  # No target while nothing cooks, whatever is passed.
  assert state_payload(RAW_WAITING, temperature=None, language="ru", now=NOW, target=57)["target"] is None


def test_waiting_state_reports_bottom_temperature():
  state = state_payload(RAW_WAITING, temperature=None, language="ru", now=NOW)
  assert (state["mode_label"], state["temperature"], state["remaining"]) == ("Ожидание", 22, None)
  assert state["keep_warm_minutes"] is None
  assert state["started_at"] is None


def test_unknown_labels_fall_back_to_raw_values():
  status = CookerStatus.from_values(["weird", "abcd", "7f00000000", "25", "5", "-1", "60"])
  state = state_payload(status, temperature=None, language="ru", now=NOW)
  assert (state["mode_label"], state["program"], state["stage_label"]) == ("weird", None, "Stage 127")
  assert state["temperature"] == 25


def test_scheduled_start_is_counted_from_the_ready_time():
  # Read at 22:29:45 for a start due at 22:32: t_precook is the time to be ready and t_func the minute
  # the schedule was set, so neither counts down by itself.
  at = NOW.replace(hour=22, minute=31, second=26)
  state = state_payload(RAW_SCHEDULED, temperature=None, language="ru", now=at)
  assert (state["mode_label"], state["delay"], state["ready_time"], state["remaining"]) == ("Отложенный старт", 1, "23:02", None)
  assert (state["cooking"], state["keep_warm"], state["started_at"], state["temperature"]) == (True, False, None, 48)
  assert state_payload(RAW_SCHEDULED, temperature=None, language="ru", now=at.replace(minute=32))["delay"] == 0
  # Cookers that count a day more for tomorrow read the same.
  next_day = CookerStatus.from_values([*SCHEDULED[:5], str(1382 + 1440), *SCHEDULED[6:]])
  assert next_day.ready_minute == 1382
  assert state_payload(next_day, temperature=None, language="ru", now=at)["delay"] == 1


def test_a_ready_time_that_passed_is_tomorrows():
  # Read at 22:31:39 after asking for a dish ready at 22:27: the cooker waited, for the next day.
  passed = CookerStatus.from_values([*SCHEDULED[:5], "1347", *SCHEDULED[6:]])
  state = state_payload(passed, temperature=None, language="ru", now=NOW.replace(hour=22, minute=31, second=39))
  assert (state["delay"], state["ready_time"]) == (24 * 60 - 34, "22:27")  # the start is at 21:57, tomorrow


def test_start_time_wraps_past_midnight():
  late = CookerStatus.from_values(["autokeepwarm", "0001", "1000000000", "031e1723", "1", "750", "60"])
  assert late.start_time == "23:35"
  assert started_at(late, NOW.replace(hour=0, minute=10)) == "2026-12-02T23:35:00+03:00"
  assert started_at(RAW_WAITING, NOW) is None


def test_change_detection_ignores_the_stamp():
  first = state_payload(RAW_WAITING, temperature=None, language="ru", now=NOW)
  later = state_payload(RAW_WAITING, temperature=None, language="ru", now=NOW + timedelta(minutes=1))
  assert not changed(first, later)
  assert changed(None, later)
  assert changed(first, {**later, "mode": "running"})
