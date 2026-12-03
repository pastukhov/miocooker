# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
from datetime import datetime, timedelta, timezone

from miocooker.cooker import CookerStatus
from miocooker.state import changed, started_at, state_payload
from conftest import KEEP_WARM, RUNNING, WAITING

NOW = datetime(2026, 12, 3, 13, 18, tzinfo=timezone(timedelta(hours=3)))
RAW_KEEP_WARM = CookerStatus.from_values(KEEP_WARM)
RAW_RUNNING = CookerStatus.from_values(RUNNING)
RAW_WAITING = CookerStatus.from_values(WAITING)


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
  assert state["keep_warm"] is False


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
