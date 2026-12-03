# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
import pytest

from miocooker import profiles
from miocooker.cooker import Cooker, CookerStatus
from miocooker.protocol import MiioDeviceError
from conftest import KEEP_WARM, RUNNING, WAITING


def cooker_for(fake) -> Cooker:
  return Cooker("127.0.0.1", "0123456789abcdef0123456789abcdef", port=fake.port, timeout=1, retries=0)


def test_keep_warm_status():
  status = CookerStatus.from_values(KEEP_WARM)
  assert (status.mode, status.menu, status.program.id) == ("autokeepwarm", "0001", "jingzhu")
  assert (status.stage, status.stage_state, status.finished) == ("1000004200", 16, True)
  assert status.temperature is None
  assert status.start_time == "10:41"
  assert (status.remaining, status.duration, status.cooking_delayed) == (114, 60, 695)
  assert (status.hardware_version, status.firmware_version) == (3, 26)
  assert status.favorite == "0104"


def test_waiting_status():
  status = CookerStatus.from_values(WAITING)
  assert (status.mode, status.stage, status.temperature) == ("waiting", None, 22)
  assert (status.start_time, status.remaining, status.cooking_delayed) == (None, 60, None)


def test_running_status():
  status = CookerStatus.from_values(RUNNING)
  assert (status.mode, status.stage_state, status.start_time) == ("running", 3, "11:35")
  assert status.temperature is None
  assert not status.finished


def test_integer_temp_and_short_replies():
  status = CookerStatus.from_values(["precook", 1, "null", 21, "769", "1180", 60])
  assert (status.mode, status.menu, status.temperature, status.cooking_delayed) == ("precook", "0001", 21, 1180)
  with pytest.raises(ValueError):
    CookerStatus.from_values(["waiting"])
  with pytest.raises(ValueError):
    CookerStatus.from_values({"func": "waiting"})
  with pytest.raises(ValueError):
    CookerStatus.from_values(["waiting", "0001", "null", "22", "soon", "-1", "60"])


def test_program_for_menu():
  assert profiles.program_for_menu("0103").id == "cooking"
  assert profiles.program_for_menu("1").id == "jingzhu"
  assert profiles.program_for_menu("abcd") is None


def test_model_groups():
  assert profiles.group_for_model("chunmi.cooker.normal2") == "MODEL_NORMAL_GROUP1"
  assert profiles.group_for_model("chunmi.cooker.normal3") == "MODEL_NORMAL_GROUP2"
  assert profiles.group_for_model("chunmi.cooker.press1") == "MODEL_PRESSURE"
  assert profiles.group_for_model(None) == profiles.DEFAULT_GROUP
  assert len(profiles.profile_hex("MODEL_NORMAL_GROUP1", "kuaizhu")) == 242
  with pytest.raises(ValueError):
    profiles.profile_hex("MODEL_NORMAL_GROUP1", "quick_rice")
  assert len(profiles.profile_hex("MODEL_PRESSURE", "quick_rice")) == 228


def test_profile_validation():
  assert profiles.valid_profile_hex(profiles.profile_hex("MODEL_NORMAL_GROUP1", "cake"))
  assert profiles.valid_profile_hex("AB" * 121)
  assert not profiles.valid_profile_hex("AB" * 120)
  assert not profiles.valid_profile_hex("zz" * 121)
  assert not profiles.valid_profile_hex("kuaizhu")


def test_profile_times():
  # Read from the header as the Mi Home plugin reads it: hours and minutes, the range allowed.
  group = profiles.PROFILES["MODEL_NORMAL_GROUP1"]
  times = profiles.profile_times(group["zhuzhou"])
  assert (times.minutes, times.minutes_max, times.minutes_min) == (90, 240, 40)
  assert times.settable is True
  fixed = profiles.profile_times(group["jingzhu"])
  assert (fixed.minutes, fixed.settable) == (60, False)
  assert profiles.profile_times(group["baowen"]).minutes_min == 1
  assert profiles.profile_times(group["yoghurt"]).minutes_max == 720
  # The same program differs between cooker groups.
  assert profiles.profile_times(profiles.PROFILES["MODEL_PRESSURE"]["cake"]).minutes == 50
  assert profiles.profile_times(profiles.PROFILES["MODEL_NORMAL_GROUP1"]["cake"]).minutes == 60


def test_checksum_of_the_factory_profiles():
  # Most factory profiles end with the checksum; the rest were captured with other bytes there.
  verified = sum(
    profiles.checksum(bytes.fromhex(profile)[:-2]) == int(profile[-4:], 16)
    for programs in profiles.PROFILES.values() for profile in programs.values()
  )
  assert verified == 27
  profile = profiles.PROFILES["MODEL_NORMAL_GROUP1"]["refan"]  # one without a valid checksum
  assert profiles.checksum(bytes.fromhex(profile)[:-2]) != int(profile[-4:], 16)
  changed = bytes.fromhex(profiles.with_duration(profile, 33))
  assert profiles.checksum(changed[:-2]) == (changed[-2] << 8) | changed[-1]


def test_with_duration():
  profile = profiles.PROFILES["MODEL_NORMAL_GROUP1"]["zhuzhou"]
  changed = bytes.fromhex(profiles.with_duration(profile, 125))
  assert (changed[3], changed[4]) == (2, 5)  # hours, minutes
  assert changed[11:-2] == bytes.fromhex(profile)[11:-2]  # the temperature steps are the app's
  assert profiles.profile_times(changed.hex()).minutes == 125
  for program, minutes in (("jingzhu", 60), ("zhuzhou", 241), ("zhuzhou", 0), ("zhuzhou", True), ("zhuzhou", "90")):
    with pytest.raises(ValueError):
      profiles.with_duration(profiles.PROFILES["MODEL_NORMAL_GROUP1"][program], minutes)


async def test_info_updates_model(fake_cooker):
  fake_cooker.outcomes["miio.info"] = [{
    "model": "chunmi.cooker.normal3", "firmware_version": "1.2.8", "hardware_version": "V3",
    "mac": "40:31:3C:12:34:56", "token": "must-not-leak",
  }]
  cooker = cooker_for(fake_cooker)
  try:
    info = await cooker.info()
  finally:
    cooker.close()
  assert info == {
    "model": "chunmi.cooker.normal3", "firmware_version": "1.2.8",
    "hardware_version": "V3", "mac": "40:31:3C:12:34:56",
  }
  assert cooker.group == "MODEL_NORMAL_GROUP2"
  assert fake_cooker.requests[0] == {"id": 1, "method": "miio.info", "params": []}


async def test_status_and_history(fake_cooker):
  fake_cooker.outcomes["get_prop"] = [KEEP_WARM]
  fake_cooker.outcomes["get_temp_history"] = [["161515161c242a3031"], ["0"], []]
  cooker = cooker_for(fake_cooker)
  try:
    assert (await cooker.status()).mode == "autokeepwarm"
    assert await cooker.temperature_history() == (0x16, 0x15, 0x15, 0x16, 0x1C, 0x24, 0x2A, 0x30, 0x31)
    assert await cooker.temperature_history() == ()
    assert await cooker.temperature_history() == ()
  finally:
    cooker.close()


async def test_start_program_and_profile(fake_cooker):
  fake_cooker.outcomes["set_start"] = [["ok"]]
  cooker = cooker_for(fake_cooker)
  try:
    sent = await cooker.start("kuaizhu")
    assert sent == profiles.profile_hex("MODEL_NORMAL_GROUP1", "kuaizhu")
    raw = profiles.profile_hex("MODEL_NORMAL_GROUP1", "cake").upper()
    assert await cooker.start(raw) == raw.lower()
    with pytest.raises(ValueError):
      await cooker.start("nonexistent")
  finally:
    cooker.close()
  assert [request["params"] for request in fake_cooker.requests] == [
    [sent], [raw.lower()],
  ]


async def test_start_with_another_duration(fake_cooker):
  fake_cooker.outcomes["set_start"] = [["ok"]]
  cooker = cooker_for(fake_cooker)
  try:
    sent = await cooker.start("zhuzhou", 120)
  finally:
    cooker.close()
  assert sent == profiles.with_duration(profiles.profile_hex("MODEL_NORMAL_GROUP1", "zhuzhou"), 120)
  assert profiles.profile_times(sent).minutes == 120
  assert [request["params"] for request in fake_cooker.requests] == [[sent]]


async def test_stop_uses_end02(fake_cooker):
  cooker = cooker_for(fake_cooker)
  try:
    assert await cooker.stop() == "end02"
  finally:
    cooker.close()
  assert fake_cooker.requests[0] == {"id": 1, "method": "set_func", "params": ["end02"]}


async def test_stop_falls_back_to_end(fake_cooker):
  fake_cooker.outcomes["set_func"] = [MiioDeviceError(-5000, "Invalid json."), ["ok"]]
  cooker = cooker_for(fake_cooker)
  try:
    assert await cooker.stop() == "end"
  finally:
    cooker.close()
  assert [request["params"] for request in fake_cooker.requests] == [["end02"], ["end"]]


async def test_stop_keeps_recoverable_errors_for_the_retry(fake_cooker):
  fake_cooker.outcomes["set_func"] = [MiioDeviceError(-9999, "user ack timeout")]
  cooker = cooker_for(fake_cooker)
  try:
    with pytest.raises(MiioDeviceError) as info:
      await cooker.stop()
  finally:
    cooker.close()
  assert info.value.code == -9999
  assert len(fake_cooker.requests) == 1
