# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
import asyncio
import json
import tempfile
from datetime import datetime
from pathlib import Path

import pytest
from types import SimpleNamespace

from miocooker import profiles
from miocooker.cooker import CookerStatus
from miocooker.protocol import MiioError
from conftest import HOLD_RUNNING, RUNNING, WAITING, make_bridge

async def test_start_command():
  bridge, cooker, broker = make_bridge()
  result = await bridge._execute(broker, b'{"action":"start","profile":"kuaizhu","request_id":"r1"}')
  assert result["ok"] is True and result["error"] is None
  assert (result["action"], result["request_id"], result["program"]) == ("start", "r1", "kuaizhu")
  assert result["profile"] == profiles.profile_hex("MODEL_NORMAL_GROUP1", "kuaizhu")
  # The saved setting rides along, on by default; the factory profile of this program keeps warm anyway.
  assert cooker.calls[0] == ("start", result["profile"], None, None, True)
  assert result["auto_keep_warm"] is True
  # The state is refreshed right after the command.
  assert broker.to(bridge.topics.state) == [result["state"]]
  assert broker.published[0] == (bridge.topics.state, result["state"], True)
  assert result["state"]["keep_warm"] is True
  assert result["state"]["auto_keep_warm"] is True


async def test_stop_and_status_commands():
  bridge, cooker, broker = make_bridge()
  stopped = await bridge._execute(broker, b'{"action":"stop"}')
  assert stopped["ok"] is True and ("stop",) in cooker.calls
  status = await bridge._execute(broker, b'{"action":"status","request_id":42}')
  assert (status["ok"], status["request_id"], status["state"]["mode"]) == (True, 42, "autokeepwarm")
  # The temperature travels in the status itself; the recorded curve is not asked for.
  assert cooker.calls[-2:] == [("status",), ("status",)]
  assert status["state"]["temperature"] == 64


async def test_raw_is_disabled_by_default():
  bridge, cooker, broker = make_bridge()
  result = await bridge._execute(broker, b'{"action":"raw","method":"set_func","params":["nowarn"]}')
  assert (result["ok"], result["action"]) == (False, "raw")
  assert "allow_raw" in result["error"]
  assert cooker.calls == []


async def test_raw_when_allowed():
  bridge, cooker, broker = make_bridge(allow_raw=True)
  result = await bridge._execute(broker, b'{"action":"raw","method":"get_prop","params":["menu"]}')
  assert (result["ok"], result["result"]) == (True, ["ok"])
  assert cooker.calls[0] == ("raw", "get_prop", ["menu"])
  profile = profiles.profile_hex("MODEL_NORMAL_GROUP1", "cake")
  started = await bridge._execute(broker, json.dumps({"action": "start", "profile_hex": profile}).encode())
  assert (started["ok"], started["program"]) == (True, None)
  assert cooker.calls[2] == ("start", profile, None)


async def test_start_with_another_duration():
  bridge, cooker, broker = make_bridge()
  result = await bridge._execute(broker, b'{"action":"start","profile":"zhuzhou","minutes":120}')
  assert (result["ok"], result["program"], result["minutes"]) == (True, "zhuzhou", 120)
  assert cooker.calls[0] == ("start", result["profile"], 120, None, True)
  # The number must be whole; the range is the cooker client's to check.
  for minutes in ('"120"', "120.5", "true", "[120]"):
    result = await bridge._execute(
      broker, f'{{"action":"start","profile":"zhuzhou","minutes":{minutes}}}'.encode(),
    )
    assert (result["ok"], result.get("minutes")) == (False, None), minutes
    assert "'minutes' must be a whole number" in result["error"], minutes
  # Only the first command reached the cooker, followed by its state read.
  assert [call[0] for call in cooker.calls] == ["start", "status"]


async def test_start_with_a_delay():
  bridge, cooker, broker = make_bridge()
  result = await bridge._execute(broker, b'{"action":"start","profile":"kuaizhu","delay":120}')
  assert (result["ok"], result["program"], result["delay"]) == (True, "kuaizhu", 120)
  factory = profiles.profile_hex("MODEL_NORMAL_GROUP1", "kuaizhu")
  assert cooker.calls[0] == ("start", factory, None, 120, True)
  assert result["profile"] == profiles.with_delay(factory, 120, cooker.clock)
  assert bytes.fromhex(result["profile"])[9] & 0x80  # the flag of a later start
  # The state read afterwards says the cooker waits for the start, and when the dish is ready.
  assert (result["state"]["mode"], result["state"]["ready_time"], result["state"]["remaining"]) == ("precook", "14:40", None)
  # The number must be whole; the cooker client checks that the delay and the program fit in a day.
  for delay in ('"120"', "120.5", "true", "[120]"):
    result = await bridge._execute(broker, f'{{"action":"start","profile":"kuaizhu","delay":{delay}}}'.encode())
    assert (result["ok"], result.get("delay")) == (False, None), delay
    assert "'delay' must be a whole number" in result["error"], delay
  for delay in ("0", "-5"):
    result = await bridge._execute(broker, f'{{"action":"start","profile":"kuaizhu","delay":{delay}}}'.encode())
    assert (result["ok"], "at least 1" in result["error"]) == (False, True), delay
  # Past midnight the dish is ready the next day; a delay of a day with the program is not sent.
  cooker.clock = datetime(2026, 12, 3, 23, 30)
  result = await bridge._execute(broker, b'{"action":"start","profile":"kuaizhu","delay":60}')
  assert result["ok"] is True and profiles.ready_time(result["profile"]) == (1, 10)
  result = await bridge._execute(broker, b'{"action":"start","profile":"kuaizhu","delay":1400}')
  assert result["ok"] is False and "within a day" in result["error"]
  # The four malformed numbers never reached the cooker client; the four values it rejected sent nothing.
  assert [call[0] for call in cooker.calls] == ["start", "status", "start", "start", "start", "status", "start"]


async def test_hold_command():
  bridge, cooker, broker = make_bridge()
  result = await bridge._execute(broker, b'{"action":"hold","temperature":60,"minutes":90}')
  assert (result["ok"], result["action"], result["temperature"], result["minutes"]) == (True, "hold", 60, 90)
  # The sensor is held below the water, which reads higher.
  assert (result["sensor_target"], cooker.calls[0]) == (54, ("hold", 54, 90))
  assert result["profile"] == profiles.hold_profile("MODEL_NORMAL_GROUP1", 54, 90)
  assert bridge.hold == {"temperature": 60, "minutes": 90}
  # While the cooker runs the hold the state names its target; once idle, it is forgotten.
  cooker.value = CookerStatus.from_values(HOLD_RUNNING)
  state = await bridge._publish_state(broker, cooker.value)
  assert (state["target"], state["program"], state["temperature"]) == (60, "yoghurt", 60)
  cooker.value = CookerStatus.from_values(RUNNING)  # a program started at the panel
  state = await bridge._publish_state(broker, cooker.value)
  assert state["target"] is None and bridge.hold is None
  # A hold without the correction of the sensor.
  bridge, cooker, broker = make_bridge(sensor_slope=1, sensor_intercept=0)
  result = await bridge._execute(broker, b'{"action":"hold","temperature":60,"minutes":90}')
  assert cooker.calls[0] == ("hold", 60, 90) and result["sensor_target"] == 60


async def test_hold_needs_whole_numbers_in_range():
  bridge, cooker, broker = make_bridge()
  for payload in (
    b'{"action":"hold"}', b'{"action":"hold","temperature":60}',
    b'{"action":"hold","temperature":"60","minutes":90}', b'{"action":"hold","temperature":60.5,"minutes":90}',
    b'{"action":"hold","temperature":true,"minutes":90}', b'{"action":"hold","temperature":60,"minutes":[90]}',
  ):
    result = await bridge._execute(broker, payload)
    assert (result["ok"], "whole-number" in result["error"]) == (False, True), payload
  assert cooker.calls == []
  # The water's range is the bridge's to check, the time's the cooker client's.
  for payload in (b'{"action":"hold","temperature":31,"minutes":90}', b'{"action":"hold","temperature":98,"minutes":90}'):
    result = await bridge._execute(broker, payload)
    assert result["ok"] is False and "32 to 97" in result["error"], payload
  result = await bridge._execute(broker, b'{"action":"hold","temperature":60,"minutes":2000}')
  assert result["ok"] is False and "1 to 720" in result["error"]
  assert bridge.hold is None and cooker.calls == []


async def test_keeping_warm_afterwards_is_a_saved_setting(tmp_path):
  path = tmp_path / "settings.json"
  bridge, cooker, broker = make_bridge(settings_path=path)
  assert bridge.auto_keep_warm is True and not path.exists()
  # On by default, as in Mi Home: cooking ends in keep warm too, where its factory profile does not.
  result = await bridge._execute(broker, b'{"action":"start","profile":"cooking"}')
  factory = profiles.profile_hex("MODEL_NORMAL_GROUP1", "cooking")
  assert bytes.fromhex(factory)[10] & 0x80 == 0
  assert (result["ok"], result["auto_keep_warm"]) == (True, True)
  assert result["profile"] == profiles.with_keep_warm(factory, True)
  assert cooker.calls[0] == ("start", factory, None, None, True)
  assert result["state"]["auto_keep_warm"] is True
  # A program that may not keep warm is started as it is.
  cooker.calls.clear()
  result = await bridge._execute(broker, b'{"action":"start","profile":"cake"}')
  assert "auto_keep_warm" not in result and result["profile"] == profiles.profile_hex("MODEL_NORMAL_GROUP1", "cake")
  assert cooker.calls[0] == ("start", result["profile"], None)
  # Switched off, as the page does: saved, published, and every start that may ends without keeping warm.
  cooker.calls.clear()
  result = await bridge._execute(broker, b'{"action":"settings","auto_keep_warm":false}')
  assert (result["ok"], result["action"], result["auto_keep_warm"]) == (True, "settings", False)
  assert json.loads(path.read_text(encoding="utf-8")) == {"auto_keep_warm": False}
  assert bridge.auto_keep_warm is False and cooker.calls == []  # the setting is the gateway's own
  states = broker.to(bridge.topics.state)
  assert states[-1]["auto_keep_warm"] is False and states[-2]["auto_keep_warm"] is True
  result = await bridge._execute(broker, b'{"action":"start","profile":"kuaizhu"}')
  factory = profiles.profile_hex("MODEL_NORMAL_GROUP1", "kuaizhu")
  assert bytes.fromhex(factory)[10] & 0x80  # the factory profile would keep warm
  assert (result["auto_keep_warm"], result["profile"]) == (False, profiles.with_keep_warm(factory, False))
  assert cooker.calls[-2] == ("start", factory, None, None, False)
  # A value asked for in a command counts for that start alone and leaves the setting as it was.
  result = await bridge._execute(broker, b'{"action":"start","profile":"kuaizhu","auto_keep_warm":true}')
  assert (result["auto_keep_warm"], result["profile"]) == (True, profiles.with_keep_warm(factory, True))
  assert bridge.auto_keep_warm is False and json.loads(path.read_text(encoding="utf-8")) == {"auto_keep_warm": False}
  # Like any command, it may carry a label for its result.
  result = await bridge._execute(broker, b'{"action":"settings","auto_keep_warm":true,"request_id":"r2"}')
  assert (result["ok"], result["request_id"], result["auto_keep_warm"]) == (True, "r2", True)
  assert bridge.auto_keep_warm is True
  # A gateway started again reads the file.
  again, _, _ = make_bridge(settings_path=path)
  assert again.auto_keep_warm is True
  # Only true or false, only for a program that may keep warm; a malformed command changes nothing.
  cooker.calls.clear()
  for payload in (
    b'{"action":"start","profile":"kuaizhu","auto_keep_warm":"false"}',
    b'{"action":"start","profile":"kuaizhu","auto_keep_warm":1}',
    b'{"action":"start","profile":"cake","auto_keep_warm":true}',
    b'{"action":"hold","auto_keep_warm":true}',
    b'{"action":"settings"}',
    b'{"action":"settings","auto_keep_warm":"false"}',
    b'{"action":"settings","auto_keep_warm":false,"profile":"cake"}',
  ):
    result = await bridge._execute(broker, payload)
    assert result["ok"] is False, payload
  assert cooker.calls == [] and json.loads(path.read_text(encoding="utf-8")) == {"auto_keep_warm": True}
  assert bridge.auto_keep_warm is True


async def test_the_setting_changes_while_the_cooker_is_away(tmp_path):
  bridge, cooker, broker = make_bridge(settings_path=tmp_path / "settings.json")
  await bridge._publish_state(broker, cooker.value)
  cooker.fail = True
  cooker.calls.clear()
  result = await bridge._execute(broker, b'{"action":"settings","auto_keep_warm":false}')
  # Nothing is asked of the cooker, so its absence does not delay the answer; the last state goes out anew.
  assert (result["ok"], result["state"], cooker.calls) == (True, None, [])
  assert broker.to(bridge.topics.state)[-1]["auto_keep_warm"] is False
  assert broker.to(bridge.topics.state)[-1]["keep_warm"] is True
  # A file that cannot be written leaves the setting alone, and names the failure.
  bridge, cooker, broker = make_bridge(settings_path=Path(tempfile.mkdtemp()) / "missing" / "settings.json")
  result = await bridge._execute(broker, b'{"action":"settings","auto_keep_warm":false}')
  assert (result["ok"], result["error"]) == (False, "The setting cannot be saved to settings.json (FileNotFoundError)")
  assert bridge.auto_keep_warm is True


async def test_a_program_replaces_the_hold():
  bridge, cooker, broker = make_bridge()
  await bridge._execute(broker, b'{"action":"hold","temperature":60,"minutes":90}')
  await bridge._execute(broker, b'{"action":"start","profile":"kuaizhu"}')
  assert bridge.hold is None


async def test_a_refused_start_leaves_the_hold():
  # The hold goes on while it is running, whatever a bad command or a cooker that did not answer.
  bridge, cooker, broker = make_bridge()
  await bridge._execute(broker, b'{"action":"hold","temperature":60,"minutes":90}')
  cooker.calls.clear()
  for payload in (
    b'{"action":"start","profile":"no-such-program"}', b'{"action":"start","profile":"kuaizhu","minutes":"30"}',
    json.dumps({"action": "start", "profile": profiles.profile_hex("MODEL_NORMAL_GROUP1", "cake")}).encode(),
  ):
    result = await bridge._execute(broker, payload)
    assert (result["ok"], result["state"]) == (False, None), payload
  assert cooker.calls == [] and bridge.hold == {"temperature": 60, "minutes": 90}
  cooker.fail = True
  result = await bridge._execute(broker, b'{"action":"start","profile":"kuaizhu"}')
  assert result["ok"] is False and [call[0] for call in cooker.calls] == ["start"]
  assert bridge.hold == {"temperature": 60, "minutes": 90}


async def test_raw_profile_needs_opt_in():
  bridge, cooker, broker = make_bridge()
  profile = profiles.profile_hex("MODEL_NORMAL_GROUP1", "cake")
  result = await bridge._execute(broker, json.dumps({"action": "start", "profile": profile}).encode())
  assert result["ok"] is False and "allow_raw" in result["error"]
  assert cooker.calls == []


async def test_bad_commands_are_reported():
  bridge, cooker, broker = make_bridge()
  for payload, fragment in [
    (b"not json", "JSON"), (b"[1, 2]", "JSON object"), (b'{"action":"fly"}', "Unknown action"),
    (b'{"action":"start"}', "profile"), (b'{"action":"start","profile":5}', "profile"),
    (b'{"action":"start","profile":"lasagna"}', "lasagna"),
    (b'{"action":"raw","method":"miio.info"}', "allow_raw"),
  ]:
    result = await bridge._execute(broker, payload)
    assert (result["ok"], result["error"] is not None) == (False, True), payload
    assert fragment in result["error"], payload
  assert cooker.calls == []


async def test_device_failure_keeps_the_error():
  bridge, cooker, broker = make_bridge()
  cooker.fail = True
  result = await bridge._execute(broker, b'{"action":"start","profile":"kuaizhu"}')
  assert result["ok"] is False and "did not answer" in result["error"]
  assert result["state"] is None
  assert broker.to(bridge.topics.state) == []


async def test_state_is_published_only_when_it_changes():
  bridge, cooker, broker = make_bridge()
  await bridge._publish_state(broker, cooker.value)
  assert len(broker.to(bridge.topics.state)) == 1
  await bridge._publish_state(broker, cooker.value)
  assert len(broker.to(bridge.topics.state)) == 1
  cooker.value = CookerStatus.from_values(RUNNING)
  await bridge._publish_state(broker, cooker.value)
  states = broker.to(bridge.topics.state)
  assert len(states) == 2
  assert (states[0]["mode"], states[1]["mode"]) == ("autokeepwarm", "running")
  # The reading in the status stands in for `temp`, which carries a time while the cooker works.
  assert (states[0]["temperature"], states[1]["temperature"]) == (64, 83)
  assert ("history",) not in cooker.calls
  # A cooker that reports no readings in `custom` is asked for its recorded curve.
  cooker.value = CookerStatus.from_values([*RUNNING[:11], "ffffffffffff011e"])
  state = await bridge._publish_state(broker, cooker.value)
  assert state["temperature"] == 62 and cooker.calls[-1] == ("history",)


async def drive_poll(bridge, broker, until, timeout=5):
  task = asyncio.create_task(bridge._poll(broker))
  try:
    async with asyncio.timeout(timeout):
      while not until():
        await asyncio.sleep(0.01)
  finally:
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
      await task


async def test_first_answer_announces_reachability():
  bridge, cooker, broker = make_bridge(poll_interval=0.01)
  await drive_poll(bridge, broker, lambda: bridge._reachable is True)
  assert broker.to(bridge.topics.reachable) == ["online"]
  assert cooker.calls[0] == ("status",)
  assert len(broker.to(bridge.topics.state)) == 1


async def test_poll_reports_reachability():
  bridge, cooker, broker = make_bridge(poll_interval=0.01, idle_poll_interval=0.01)
  cooker.fail = True
  await drive_poll(bridge, broker, lambda: bridge._reachable is False)
  assert cooker.calls[0] == ("status",) and bridge._reachable is False
  assert broker.to(bridge.topics.reachable) == ["offline"]
  assert broker.to(bridge.topics.state) == []


async def test_poll_recovers():
  bridge, cooker, broker = make_bridge(poll_interval=0.01, idle_poll_interval=0.5)
  cooker.value = CookerStatus.from_values(["waiting", "0001", "null", "22", "60", "-1", "60"])
  cooker.fail = True
  await drive_poll(bridge, broker, lambda: bridge._reachable is False)
  cooker.fail = False
  await drive_poll(bridge, broker, lambda: bridge._reachable is True)
  assert broker.to(bridge.topics.reachable) == ["offline", "online"]
  assert broker.to(bridge.topics.state)[-1]["mode"] == "waiting"
  assert bridge._interval(cooker.value) == 0.5
  assert bridge._interval(CookerStatus.from_values(RUNNING)) == 0.01


async def test_refresh_info_updates_discovery_once():
  bridge, cooker, broker = make_bridge()
  bridge._device_id = "miocooker_40313c123456"
  bridge._discovery = bridge._discovery_message()
  topic = "homeassistant/device/miocooker_40313c123456/config"
  await bridge._refresh_info(broker)
  assert broker.to(topic) == []  # the cooker still does not answer miio.info
  cooker.info_available = True
  await bridge._refresh_info(broker)
  assert broker.to(topic) == []  # and the retry interval has not passed yet
  bridge._info_tried = 0.0  # ten minutes later
  await bridge._refresh_info(broker)
  payload = json.loads(broker.to(topic)[0])
  assert (payload["device"]["model"], payload["device"]["sw_version"]) == ("chunmi.cooker.normal2", "2.1.3")
  await bridge._refresh_info(broker)
  assert len(broker.to(topic)) == 1
  assert ("info", 3.0) in cooker.calls


async def test_refresh_info_without_discovery():
  bridge, cooker, broker = make_bridge(home_assistant=False)
  cooker.info_available = True
  bridge._device_id = "miocooker_40313c123456"
  await bridge._refresh_info(broker)
  assert broker.published == []
  assert bridge._discovery is None and bridge.cooker.model == "chunmi.cooker.normal2"


async def test_identity_prefers_info_then_config(monkeypatch):
  import miocooker.service as module

  monkeypatch.setattr(module, "arp_mac", lambda ip: pytest.fail("ARP must not be needed"))
  bridge, cooker, broker = make_bridge(cooker_mac="40313c123456")
  assert await bridge._identify() == "miocooker_40313c123456"
  bridge, cooker, broker = make_bridge()
  cooker.info_available = True
  assert await bridge._identify() == "miocooker_40313c123456"


async def test_identity_falls_back_to_arp_then_handshake(monkeypatch):
  import miocooker.service as module

  bridge, cooker, broker = make_bridge()
  monkeypatch.setattr(module, "arp_mac", lambda ip: bytes.fromhex("40313c123456"))
  assert await bridge._identify() == "miocooker_40313c123456"
  seen = []
  def arp(ip):
    seen.append(ip)
    return bytes.fromhex("aabbccddeeff") if len(seen) > 1 else None

  monkeypatch.setattr(module, "arp_mac", arp)
  cooker.client = SimpleNamespace(handshake=failing_handshake)
  with pytest.raises(ValueError, match="cooker.mac"):
    await bridge._identify()
  cooker.client = SimpleNamespace(handshake=ok_handshake)
  assert await bridge._identify() == "miocooker_aabbccddeeff"
  assert seen == ["192.0.2.10"] * 2


async def ok_handshake():
  return b"\x07\x27\x94\x04", 1


async def failing_handshake():
  raise MiioError("192.0.2.10 did not answer in time")


async def test_hold_recipes():
  # A dish that is a hold: the recipe's water temperature and time, the multicooker's chosen by the cook.
  bridge, cooker, broker = make_bridge()
  band = bridge.config.hold_band
  result = await bridge._execute(broker, b'{"action":"start","profile":"stewing"}')
  assert (result["ok"], result["program"], result["temperature"], result["minutes"]) == (True, "stewing", 95, 120)
  assert cooker.calls[0] == ("hold", band(95), 120) and result["profile"] == profiles.hold_profile(profiles.DEFAULT_GROUP, band(95), 120)
  assert bridge.hold == {"temperature": 95, "minutes": 120}
  # While the cooker runs it the state names the dish and its target, not the yoghurt program.
  cooker.value = CookerStatus.from_values(HOLD_RUNNING)
  state = await bridge._publish_state(broker, cooker.value)
  assert (state["program"], state["program_label"], state["target"]) == ("stewing", "Тушение", 95)
  # Another program ends it; a program started at the panel is never called by a recipe's name.
  cooker.value = CookerStatus.from_values(RUNNING)
  state = await bridge._publish_state(broker, cooker.value)
  assert (state["program"], state["target"], bridge.hold) == ("jingzhu", None, None)
  result = await bridge._execute(broker, b'{"action":"start","profile":"sauce","minutes":30}')
  assert (result["ok"], result["minutes"]) == (True, 30) and cooker.calls[-2] == ("hold", band(90), 30)
  result = await bridge._execute(broker, b'{"action":"start","profile":"multicooker","temperature":80}')
  assert (result["ok"], result["temperature"], result["minutes"]) == (True, 80, 60)
  assert cooker.calls[-2] == ("hold", band(80), 60)
  # A preset on a factory curve is named by its recipe while the cooker shows that curve.
  result = await bridge._execute(broker, b'{"action":"start","profile":"baby_food"}')
  assert (result["ok"], result["program"]) == (True, "baby_food")
  soup = CookerStatus.from_values([RUNNING[0], profiles.PROGRAMS["cooking"].menu, *RUNNING[2:]])
  cooker.value = soup
  state = await bridge._publish_state(broker, cooker.value)
  assert (state["program"], state["program_label"]) == ("baby_food", "Детское питание")


@pytest.mark.parametrize("command", [
  b'{"action":"start","profile":"stewing","temperature":60}',  # its temperature is the recipe's
  b'{"action":"start","profile":"stewing","delay":5}',  # a hold is not started later
  b'{"action":"start","profile":"stewing","auto_keep_warm":true}',  # nor does it keep warm
  b'{"action":"start","profile":"stewing","minutes":721}',
  b'{"action":"start","profile":"stewing","minutes":true}',
  b'{"action":"start","profile":"multicooker","temperature":120}',
  b'{"action":"start","profile":"multicooker","temperature":"80"}',
])
async def test_hold_recipes_refuse_what_they_do_not_take(command):
  bridge, cooker, broker = make_bridge()
  result = await bridge._execute(broker, command)
  assert result["ok"] is False and result["error"] and cooker.calls == []


def with_mode(values, mode):
  return CookerStatus.from_values([mode, *values[1:]])


async def test_recipe_in_steps():
  # Each step runs to its end; then the cooker, which keeps warm, is stopped and given the next step.
  from miocooker import service as module
  bridge, cooker, broker = make_bridge()
  band = bridge.config.hold_band
  original, module.CHAIN_PAUSE = module.CHAIN_PAUSE, 0
  try:
    result = await bridge._execute(broker, b'{"action":"start","profile":"pilaf"}')
    assert (result["ok"], result["program"]) == (True, "pilaf") and cooker.calls[0] == ("hold", band(96), 15)
    cooker.value = CookerStatus.from_values(HOLD_RUNNING)
    state = await bridge._publish_state(broker, cooker.value)
    assert (state["program"], state["step"], state["target"]) == ("pilaf", [1, 2], 96)
    cooker.value = with_mode(WAITING, "autokeepwarm")
    state = await bridge._publish_state(broker, cooker.value)
    assert cooker.calls[2:] == [("stop",), ("hold", band(85), 30)]
    cooker.value = CookerStatus.from_values(HOLD_RUNNING)
    state = await bridge._publish_state(broker, cooker.value)
    assert (state["program"], state["step"], state["target"]) == ("pilaf", [2, 2], 85)
    # The last step ends the recipe: nothing more is sent, and the state forgets it.
    cooker.value = with_mode(WAITING, "autokeepwarm")
    state = await bridge._publish_state(broker, cooker.value)
    cooker.value = CookerStatus.from_values(WAITING)
    state = await bridge._publish_state(broker, cooker.value)
    assert "step" not in state and state["target"] is None
    assert len(cooker.calls) == 4
    # A program as the second step, with the saved choice of keeping warm.
    result = await bridge._execute(broker, b'{"action":"start","profile":"bread"}')
    assert (result["ok"], cooker.calls[-2]) == (True, ("hold", band(38), 60))
    cooker.value = CookerStatus.from_values(HOLD_RUNNING)
    await bridge._publish_state(broker, cooker.value)
    cooker.value = with_mode(WAITING, "autokeepwarm")
    state = await bridge._publish_state(broker, cooker.value)
    # The cake curve with its fifty minutes: no later start, and no keeping warm, which the cake cannot.
    assert cooker.calls[-2][0] == "stop"  # the stub leaves the minutes to the client, as named
    assert cooker.calls[-1] == ("start", profiles.PROFILES[profiles.DEFAULT_GROUP]["cake"], 50)
    # A stop at the panel ends the recipe: the second step never starts.
    cooker.value = with_mode(WAITING, "cancel")
    await bridge._publish_state(broker, cooker.value)
    cooker.value = with_mode(WAITING, "autokeepwarm")
    await bridge._publish_state(broker, cooker.value)
    assert len(cooker.calls) == 8
    # The gateway's own stop ends it too.
    result = await bridge._execute(broker, b'{"action":"start","profile":"pilaf"}')
    cooker.value = CookerStatus.from_values(HOLD_RUNNING)
    await bridge._publish_state(broker, cooker.value)
    result = await bridge._execute(broker, b'{"action":"stop"}')
    cooker.value = with_mode(WAITING, "autokeepwarm")
    await bridge._publish_state(broker, cooker.value)
    assert len(cooker.calls) == 12
    # Nothing of a single recipe is accepted.
    for command in (b'{"action":"start","profile":"pilaf","minutes":30}', b'{"action":"start","profile":"pilaf","delay":5}'):
      result = await bridge._execute(broker, command)
      assert result["ok"] is False
  finally:
    module.CHAIN_PAUSE = original
