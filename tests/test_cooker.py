# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
from datetime import datetime

import pytest

from miocooker import profiles
from miocooker.cooker import Cooker, CookerStatus
from miocooker.protocol import MiioDeviceError
from conftest import HOLD_RUNNING, KEEP_WARM, RUNNING, WAITING


def cooker_for(fake) -> Cooker:
  return Cooker("127.0.0.1", "0123456789abcdef0123456789abcdef", port=fake.port, timeout=1, retries=0)


def test_keep_warm_status():
  status = CookerStatus.from_values(KEEP_WARM)
  assert (status.mode, status.menu, status.program.id) == ("autokeepwarm", "0001", "jingzhu")
  assert (status.stage, status.stage_state, status.finished) == ("1000004200", 16, True)
  assert status.temperature is None
  assert status.start_time == "10:41"
  # Outside a scheduled wait t_precook is no ready time: it stays behind while the meal is kept warm.
  assert (status.remaining, status.duration, status.ready_minute) == (114, 60, None)
  assert (status.hardware_version, status.firmware_version) == (3, 26)
  assert status.favorite == "0104"


def test_waiting_status():
  status = CookerStatus.from_values(WAITING)
  assert (status.mode, status.stage, status.temperature) == ("waiting", None, 22)
  assert (status.start_time, status.remaining, status.ready_minute) == (None, 60, None)


def test_running_status():
  status = CookerStatus.from_values(RUNNING)
  assert (status.mode, status.stage_state, status.start_time) == ("running", 3, "11:35")
  assert status.temperature is None
  assert not status.finished


def test_integer_temp_and_short_replies():
  status = CookerStatus.from_values(["precook", 1, "null", 21, "769", "1180", 60])
  assert (status.mode, status.menu, status.temperature, status.ready_minute) == ("precook", "0001", 21, 1180)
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


def test_every_program_says_what_it_is_for():
  # One line for the cook in both languages, short enough for the note under the list
  # on the page: two lines where the list is as wide as the dial, so the fields below stand still.
  offered = {name for programs in profiles.PROFILES.values() for name in programs}
  offered |= {profiles.HOLD.id, *profiles.HOLD_RECIPES, *profiles.CHAIN_RECIPES}
  assert offered == set(profiles.PROGRAMS) | {profiles.HOLD.id}
  for program in (*profiles.PROGRAMS.values(), profiles.HOLD):
    for text in (program.description, program.description_ru):
      assert text == text.strip() and "\n" not in text and 0 < len(text) <= 60, (program.id, text)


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
    for programs in profiles.PROFILES.values() for name, profile in programs.items() if name not in profiles.PRESETS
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


def test_which_programs_start_later():
  # The flag of byte 2: rice, porridge, reheating and the like; not cake, yoghurt or keeping warm.
  # The pressure models schedule their express rice instead of plain cooking.
  always = {"jingzhu", "kuaizhu", "zhuzhou", "refan", "sweet_rice"}
  for group, programs in profiles.PROFILES.items():
    extra = {"quick_rice"} if group == "MODEL_PRESSURE" else {"cooking", "steam", "boiling", "baby_food", "macaroni", "pasta"}
    assert {name for name, profile in programs.items() if profiles.can_schedule(profile)} == always | extra, group


def test_which_programs_keep_warm():
  # The flag of byte 2: rice, porridge, reheating, cooking and the like, the programs the app gives its
  # switch "Automatically keep warm"; not cake, yoghurt or keeping warm. The pressure models offer it for
  # their cooking and express rice too.
  always = {"jingzhu", "kuaizhu", "zhuzhou", "refan", "sweet_rice"}
  for group, programs in profiles.PROFILES.items():
    extra = ({"cooking", "quick_rice"} if group == "MODEL_PRESSURE"
             else {"cooking", "steam", "boiling", "baby_food", "macaroni", "pasta"})
    assert {name for name, profile in programs.items() if profiles.can_keep_warm(profile)} == always | extra, group
  # The factory profiles differ in their choice: rice, quick rice, porridge and glutinous rice keep warm,
  # reheating and cooking do not.
  group = profiles.PROFILES["MODEL_NORMAL_GROUP1"]
  choice = {name for name in always | {"cooking"} if bytes.fromhex(group[name])[10] & 0x80}
  assert choice == {"jingzhu", "kuaizhu", "zhuzhou", "sweet_rice"}


def test_with_keep_warm():
  group = profiles.PROFILES["MODEL_NORMAL_GROUP1"]
  # Switched on for cooking, the way the app sets its switch: byte 10 gets the flag; the sum covers it.
  warmed = bytes.fromhex(profiles.with_keep_warm(group["cooking"], True))
  factory = bytes.fromhex(group["cooking"])
  assert [offset for offset in range(len(warmed) - 2) if warmed[offset] != factory[offset]] == [10]
  assert (warmed[9], warmed[10]) == (1, 0x85)  # the ready hour stays as it was
  assert int.from_bytes(warmed[-2:], "big") == profiles.checksum(warmed[:-2])
  assert profiles.with_keep_warm(warmed.hex(), True) == warmed.hex()  # already on: nothing changes
  # Switched off for quick rice, which would keep warm.
  cooled = bytes.fromhex(profiles.with_keep_warm(group["kuaizhu"], False))
  factory = bytes.fromhex(group["kuaizhu"])
  assert [offset for offset in range(len(cooled) - 2) if cooled[offset] != factory[offset]] == [10]
  assert (cooled[9], cooled[10]) == (0, 0)
  # The choice combines with another duration and a later start, whose ready minute shares the byte:
  # 125 minutes after 18:59:30 is 21:00, and two hours of porridge make the dish ready at 23:05.
  evening = datetime(2026, 12, 3, 18, 59, 30)
  both = profiles.with_keep_warm(
    profiles.with_delay(profiles.with_duration(group["zhuzhou"], 120), 125, evening), False,
  )
  raw = bytes.fromhex(both)
  assert (raw[3], raw[4], raw[9], raw[10]) == (2, 0, 0x80 | 23, 5)
  assert profiles.profile_times(both).minutes == 120 and profiles.ready_time(both) == (23, 5)
  both = profiles.with_delay(profiles.with_keep_warm(profiles.with_duration(group["zhuzhou"], 120), False), 125, evening)
  assert bytes.fromhex(both)[9:11] == bytes([0x80 | 23, 5])  # the order of the two makes no difference
  # Only for a program that may, and only on or off.
  for program in ("cake", "yoghurt", "baowen"):
    with pytest.raises(ValueError, match="cannot keep the dish warm"):
      profiles.with_keep_warm(group[program], True)
  for value in (1, 0, "true", None):
    with pytest.raises(ValueError, match="on or off"):
      profiles.with_keep_warm(group["cooking"], value)


def test_keep_warm_choice():
  group = profiles.PROFILES["MODEL_NORMAL_GROUP1"]
  # Asked for or saved, where the program may; nothing where it may not, unless it was asked to.
  assert profiles.keep_warm_choice(group["cooking"], None, True) is True
  assert profiles.keep_warm_choice(group["cooking"], None, False) is False
  assert profiles.keep_warm_choice(group["cooking"], True, False) is True
  assert profiles.keep_warm_choice(group["cake"], None, True) is None
  with pytest.raises(ValueError, match="cannot keep the dish warm"):
    profiles.keep_warm_choice(group["cake"], True, True)
  # A program id stands for its profile, in the group of the cooker; a raw profile stands for itself, in lower case.
  assert profiles.named_profile("MODEL_PRESSURE", "Quick_Rice") == profiles.PROFILES["MODEL_PRESSURE"]["quick_rice"]
  raw = profiles.PROFILES["MODEL_NORMAL_GROUP1"]["kuaizhu"].upper()
  assert profiles.named_profile("MODEL_PRESSURE", raw) == raw.lower()
  with pytest.raises(ValueError):
    profiles.named_profile("MODEL_NORMAL_GROUP1", "quick_rice")  # another group's program


def test_with_delay():
  group = profiles.PROFILES["MODEL_NORMAL_GROUP1"]
  profile = group["zhuzhou"]
  changed = bytes.fromhex(profiles.with_delay(profile, 125, datetime(2026, 12, 3, 18, 59, 30)))
  # The cooker is told when the dish is ready: 125 minutes after 19:00 plus the 90 of the porridge.
  # Byte 9 carries the flag and the hour, byte 10 the minute under the flag of auto keep warm.
  assert (changed[9], changed[10]) == (0x80 | 22, 0x80 | 35)
  assert changed[:9] == bytes.fromhex(profile)[:9] and changed[11:-2] == bytes.fromhex(profile)[11:-2]
  assert int.from_bytes(changed[-2:], "big") == profiles.checksum(changed[:-2])
  reheated = bytes.fromhex(profiles.with_delay(group["refan"], 60, datetime(2026, 12, 3, 12, 0)))
  assert (reheated[9], reheated[10]) == (0x80 | 13, 30)  # no auto keep warm to keep
  noon = datetime(2026, 12, 3, 12, 0)
  for program in ("cake", "yoghurt", "baowen"):
    with pytest.raises(ValueError, match="cannot be started later"):
      profiles.with_delay(group[program], 60, noon)
  for minutes in (0, -5, True, "60", 60.0):
    with pytest.raises(ValueError, match="at least 1"):
      profiles.with_delay(profile, minutes, noon)
  # Past midnight is simply tomorrow: 23:30, an hour and the 90 minutes of the porridge.
  sent = profiles.with_delay(profile, 60, datetime(2026, 12, 3, 23, 30))
  assert profiles.ready_time(sent) == (2, 0)
  assert tuple(bytes.fromhex(sent)[9:11]) == (0x80 | 2, 0x80 | 0)
  # The delay and the program together stay within a day: beyond that the time of day would be ambiguous.
  assert profiles.ready_time(profiles.with_delay(profile, 1349, noon)) == (11, 59)  # the next day
  with pytest.raises(ValueError, match="within a day"):
    profiles.with_delay(profile, 1350, noon)
  # A sous-vide hold is a yoghurt packet and starts now or not at all.
  with pytest.raises(ValueError, match="cannot be started later"):
    profiles.with_delay(profiles.hold_profile("MODEL_NORMAL_GROUP1", 63, 90), 60, noon)


def test_live_temperatures():
  # The last two bytes of `custom`: the bottom sensor, the value `temp` shows while idle, then a second one.
  assert CookerStatus.from_values(KEEP_WARM).live_temperatures == (0x40, 0x4B)
  assert CookerStatus.from_values(HOLD_RUNNING).live_temperatures == (0x3C, 0x32)
  waiting = CookerStatus.from_values(WAITING)
  assert (waiting.live_temperatures[0], waiting.temperature) == (22, 22)
  short = CookerStatus.from_values(["running", "0001", "03000000ff", "031e0b23", "39", "-1", "60"])
  assert short.live_temperatures is None
  assert CookerStatus.from_values([*WAITING[:-1], "zz" * 16]).live_temperatures is None


def test_sealed():
  for programs in profiles.PROFILES.values():
    for profile in programs.values():
      raw = bytes.fromhex(profiles.sealed(profile))
      assert int.from_bytes(raw[-2:], "big") == profiles.checksum(raw[:-2])
  group = profiles.PROFILES["MODEL_NORMAL_GROUP1"]
  assert profiles.sealed(group["kuaizhu"]) == group["kuaizhu"]  # a matching checksum stays
  # Two factory profiles were captured with other bytes in place of the checksum.
  sealed = profiles.sealed(group["sweet_rice"])
  assert sealed != group["sweet_rice"] and sealed[:-4] == group["sweet_rice"][:-4]
  assert profiles.sealed(sealed) == sealed


def test_hold_profile():
  factory = bytes.fromhex(profiles.PROFILES["MODEL_NORMAL_GROUP1"]["yoghurt"])
  held = bytes.fromhex(profiles.hold_profile("MODEL_NORMAL_GROUP1", 63, 90))
  # Changed: the time, the shortest allowed time, the band of 39/40 °C and the powers; the rest is the factory packet.
  assert [offset for offset in range(len(held) - 2) if held[offset] != factory[offset]] == [
    3, 4, 7, 72, 73, 92, 93, 99, 103, 105, 106,
  ]
  assert (held[3], held[4], held[7], held[8]) == (1, 30, 0, 0)
  assert (held[72], held[92], held[99], held[103], held[106]) == (62, 63, 63, 62, 63)
  assert (held[73], held[93], held[105]) == (16, 16, 16)
  assert int.from_bytes(held[-2:], "big") == profiles.checksum(held[:-2])
  assert profiles.profile_times(held.hex()).minutes == 90
  # Only whole numbers within what the cooker is known to hold.
  for target, minutes in ((29, 90), (86, 90), (63, 0), (63, 721), ("63", 90), (63, 90.0), (True, 90)):
    with pytest.raises(ValueError):
      profiles.hold_profile("MODEL_NORMAL_GROUP1", target, minutes)
  for group in ("MODEL_NORMAL_GROUP1", "MODEL_NORMAL_GROUP2", "MODEL_NORMAL1"):
    assert profiles.hold_profile(group, 63, 90) == held.hex()
  # The pressure models keep another layout.
  with pytest.raises(ValueError, match="no known constant-temperature"):
    profiles.hold_profile("MODEL_PRESSURE", 63, 90)
  assert [group for group in profiles.PROFILES if profiles.holds(group)] == [
    "MODEL_NORMAL_GROUP1", "MODEL_NORMAL_GROUP2", "MODEL_NORMAL1",
  ]


async def test_hold_sends_the_packet(fake_cooker):
  fake_cooker.outcomes["set_start"] = [["ok"]]
  cooker = cooker_for(fake_cooker)
  try:
    sent = await cooker.hold(63, 90)
  finally:
    cooker.close()
  assert sent == profiles.hold_profile(profiles.DEFAULT_GROUP, 63, 90)
  assert fake_cooker.requests[0] == {"id": 1, "method": "set_start", "params": [sent]}


async def test_start_seals_what_it_sends(fake_cooker):
  fake_cooker.outcomes["set_start"] = [["ok"]]
  cooker = cooker_for(fake_cooker)
  factory = profiles.PROFILES["MODEL_NORMAL_GROUP1"]["sweet_rice"]
  try:
    sent = await cooker.start("sweet_rice")
    raw = await cooker.start(factory.upper())
  finally:
    cooker.close()
  assert sent == profiles.sealed(factory) == raw
  assert sent != factory
  assert [request["params"] for request in fake_cooker.requests] == [[sent], [raw]]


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


async def test_start_with_a_delay(fake_cooker):
  fake_cooker.outcomes["set_start"] = [["ok"]]
  cooker = cooker_for(fake_cooker)
  now = datetime(2026, 12, 3, 18, 59, 30)
  try:
    sent = await cooker.start("zhuzhou", 120, delay=125, now=now)
    with pytest.raises(ValueError, match="cannot be started later"):
      await cooker.start("cake", delay=60, now=now)
  finally:
    cooker.close()
  shorter = profiles.with_duration(profiles.profile_hex("MODEL_NORMAL_GROUP1", "zhuzhou"), 120)
  assert sent == profiles.with_delay(shorter, 125, now)
  assert profiles.profile_times(sent).minutes == 120
  assert [request["params"] for request in fake_cooker.requests] == [[sent]]


async def test_start_with_or_without_keeping_warm(fake_cooker):
  fake_cooker.outcomes["set_start"] = [["ok"]]
  cooker = cooker_for(fake_cooker)
  factory = profiles.profile_hex("MODEL_NORMAL_GROUP1", "cooking")
  try:
    sent = await cooker.start("cooking", auto_keep_warm=True)
    with pytest.raises(ValueError, match="cannot keep the dish warm"):
      await cooker.start("cake", auto_keep_warm=False)
    untouched = await cooker.start("cake")
  finally:
    cooker.close()
  # The bit of the choice set, the sum computed over it; a refused start sends nothing.
  assert sent == profiles.with_keep_warm(factory, True)
  assert untouched == profiles.profile_hex("MODEL_NORMAL_GROUP1", "cake")
  assert [request["params"] for request in fake_cooker.requests] == [[sent], [untouched]]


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
