# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""Remote commands are bounded, checked against live state and never retried."""

import asyncio
import json
from time import time

import pytest
from aiohttp.test_utils import TestClient, TestServer

from conftest import RUNNING, TOKEN, WAITING, FakeCooker, StubCooker, make_bridge
from miocooker import profiles
from miocooker import web as interface
from miocooker.cooker import Cooker, CookerStatus
from miocooker.protocol import MiioClient, MiioError
from test_web import free_port, origin


class GuardCooker(StubCooker):
  def __init__(self):
    super().__init__()
    self.value = CookerStatus.from_values(WAITING)
    self.sent_retries = []

  async def start(self, *args, retries=None, **options):
    self.sent_retries.append(retries)
    result = await super().start(*args, **options)
    self.value = CookerStatus.from_values(RUNNING)
    return result

  async def stop(self, *, retries=None):
    self.sent_retries.append(retries)
    return await super().stop()


def command(action="start", *, seconds=1, **values):
  body = {"action": action, "guard": {"expires_at": time() + seconds}}
  if action == "start":
    body["profile"] = "jingzhu"
  return {**body, **values}


def setup_bridge(**options):
  bridge, _, broker = make_bridge(**options)
  bridge.cooker = GuardCooker()
  return bridge, bridge.cooker, broker


async def test_guarded_start_reads_fresh_state_and_disables_wire_retry():
  bridge, cooker, broker = setup_bridge()
  result = await bridge.run_command(broker, json.dumps(command()).encode())
  assert result["ok"] is True
  assert [call[0] for call in cooker.calls] == ["status", "start", "status"]
  assert cooker.sent_retries == [0]
  assert result["state"]["cooking"] is True


@pytest.mark.parametrize("mode,error", [
  ("running", "DEVICE_BUSY"), ("autokeepwarm", "DEVICE_BUSY"),
  ("precook", "DEVICE_BUSY"), ("unexpected", "NOT_SUPPORTED_IN_CURRENT_MODE"),
])
async def test_guard_refuses_live_busy_or_unknown_mode_even_when_cache_says_idle(mode, error):
  bridge, cooker, broker = setup_bridge()
  bridge._latest = {"mode": "waiting", "cooking": False}
  values = list(WAITING)
  values[0] = mode
  cooker.value = CookerStatus.from_values(values)
  result = await bridge.run_command(broker, json.dumps(command()).encode())
  assert result["ok"] is False
  assert result["error_code"] == error
  assert cooker.calls == [("status",)]


async def test_guarded_command_expires_while_queued_and_never_runs_later():
  bridge, cooker, broker = setup_bridge()
  await bridge._turn.acquire()
  try:
    result = await asyncio.wait_for(
      bridge.run_command(broker, json.dumps(command(seconds=.04)).encode()), .3,
    )
    assert result["error_code"] == "DEVICE_UNREACHABLE"
    assert not result["ok"]
  finally:
    bridge._turn.release()
  await asyncio.sleep(.01)
  assert cooker.calls == []


async def test_guarded_deadline_during_fresh_read_sends_no_start():
  bridge, cooker, broker = setup_bridge()
  async def slow_status():
    await asyncio.sleep(10)
  cooker.status = slow_status
  result = await bridge.run_command(broker, json.dumps(command(seconds=.02)).encode())
  assert not result["ok"] and result["error_code"] == "DEVICE_UNREACHABLE"
  assert cooker.calls == []


async def test_guarded_stop_does_not_need_idle_and_is_not_retried():
  bridge, cooker, broker = setup_bridge()
  cooker.value = CookerStatus.from_values(RUNNING)
  result = await bridge.run_command(broker, json.dumps(command("stop")).encode())
  assert result["ok"] is True
  assert cooker.calls[0] == ("stop",)
  assert cooker.sent_retries == [0]


@pytest.mark.parametrize("changes", [
  {"guard": None}, {"guard": []}, {"guard": {"expires_at": True}},
  {"guard": {"expires_at": "later"}}, {"guard": {"expires_at": float("inf")}},
  {"guard": {"expires_at": float("nan")}},
  {"guard": {"expires_at": 10**400}},
  {"guard": {"expires_at": 99999999999}},
  {"guard": {"expires_at": 0, "idle": True}},
  {"action": "hold", "temperature": 60, "minutes": 0},
  {"action": "raw", "method": "set_start"},
  {"delay": 60}, {"minutes": 120},
  {"profile": profiles.profile_hex(profiles.DEFAULT_GROUP, "jingzhu")},
  {"profile_hex": profiles.profile_hex(profiles.DEFAULT_GROUP, "jingzhu")},
])
async def test_malformed_or_unsafe_guard_never_touches_cooker(changes):
  bridge, cooker, broker = setup_bridge(allow_raw=True)
  result = await bridge.run_command(broker, json.dumps(command(**changes)).encode())
  assert not result["ok"] and result["error_code"] == "INVALID_VALUE"
  assert cooker.calls == []


async def test_expired_guard_touches_no_device():
  bridge, cooker, broker = setup_bridge()
  result = await bridge.run_command(broker, json.dumps(command(seconds=-1)).encode())
  assert not result["ok"] and result["error_code"] == "DEVICE_UNREACHABLE"
  assert cooker.calls == []


async def test_acknowledged_start_stays_successful_when_refresh_exceeds_deadline():
  bridge, cooker, broker = setup_bridge()
  original_status = cooker.status
  async def status():
    if cooker.sent_retries:
      await asyncio.sleep(10)
    return await original_status()
  cooker.status = status
  result = await bridge.run_command(broker, json.dumps(command(seconds=.05)).encode())
  assert result["ok"] is True and result["state"] is None
  assert cooker.sent_retries == [0]


async def test_guarded_web_endpoint_and_machine_readable_error():
  bridge, cooker, broker = setup_bridge(web_port=free_port())
  async with TestClient(TestServer(interface.create_app(bridge, broker, bridge.config),
                                   port=bridge.config.web_port)) as client:
    view = await (await client.get("/api/state")).json()
    assert view["guarded_commands"] == 1
    headers = origin(client.port)
    result = await client.post("/api/command", json=command(), headers=headers)
    assert result.status == 200 and (await result.json())["status"] == "ok"
    busy = await client.post("/api/command", json=command(), headers=headers)
    assert busy.status == 502
    assert (await busy.json())["error_code"] == "DEVICE_BUSY"
    bad = await client.post("/api/command", json=command(delay=1), headers=headers)
    assert bad.status == 400


async def test_per_call_no_retry_is_not_global(fake_cooker):
  client = MiioClient("127.0.0.1", TOKEN, port=fake_cooker.port, timeout=.02, retries=2)
  try:
    await client.handshake()
    fake_cooker.silent = 1
    with pytest.raises(MiioError):
      await client.send("set_start", ["dummy"], retries=0)
    assert len(fake_cooker.requests) == 1
    assert client.retries == 2
    fake_cooker.silent = 2
    assert await client.send("get_prop", ["all"]) == ["ok"]
    assert [r["method"] for r in fake_cooker.requests] == ["set_start", "get_prop", "get_prop"]
  finally:
    client.close()


async def test_guarded_start_missing_ack_sends_one_real_miio_command(monkeypatch):
  class LostStartAck(FakeCooker):
    def datagram_received(self, data, addr):
      # Let the emulator record/decrypt requests, but discard its start reply.
      transport = self.transport
      class DropStartReply:
        def sendto(_, reply, peer):
          if not self.requests or self.requests[-1]["method"] != "set_start":
            transport.sendto(reply, peer)
      self.transport = DropStartReply()
      try:
        super().datagram_received(data, addr)
      finally:
        self.transport = transport

  loop = asyncio.get_running_loop()
  transport, fake = await loop.create_datagram_endpoint(LostStartAck, local_addr=("127.0.0.1", 0))
  fake.outcomes["get_prop"] = [WAITING]
  cooker = Cooker("127.0.0.1", TOKEN, port=fake.port, timeout=.02, retries=2)
  bridge, _, broker = setup_bridge()
  bridge.cooker = cooker
  try:
    result = await bridge.run_command(broker, json.dumps(command()).encode())
    assert not result["ok"] and result["error_code"] == "DEVICE_UNREACHABLE"
    assert [r["method"] for r in fake.requests] == ["get_prop", "set_start"]
  finally:
    cooker.close()
    transport.close()


class RecipeCooker(GuardCooker):
  async def hold(self, target, minutes, *, retries=None):
    self.sent_retries.append(retries)
    self.calls.append(("hold", target, minutes))
    self.value = CookerStatus.from_values(RUNNING)


async def test_guarded_start_of_a_hold_recipe():
  bridge, _, broker = setup_bridge()
  cooker = bridge.cooker = RecipeCooker()
  band = bridge.config.hold_band
  result = await bridge.run_command(broker, json.dumps(command(profile="stewing")).encode())
  assert result["ok"] is True
  assert [call for call in cooker.calls if call[0] != "status"] == [("hold", band(95), 120)]
  assert (result["temperature"], result["minutes"], cooker.sent_retries) == (95, 120, [0])
  assert bridge.hold == {"temperature": 95, "minutes": 120}
  # The time is the recipe's, and it keeps nothing warm: neither field is accepted.
  for changes in ({"minutes": 60}, {"auto_keep_warm": False}):
    cooker.calls.clear()
    result = await bridge.run_command(broker, json.dumps(command(profile="stewing", **changes)).encode())
    assert result["ok"] is False and cooker.calls == []


async def test_guarded_start_of_a_recipe_in_steps():
  from miocooker import service as module
  original, module.CHAIN_PAUSE = module.CHAIN_PAUSE, 0
  try:
    bridge, _, broker = setup_bridge()
    cooker = bridge.cooker = RecipeCooker()
    band = bridge.config.hold_band
    result = await bridge.run_command(broker, json.dumps(command(profile="pilaf")).encode())
    assert result["ok"] is True and result["program"] == "pilaf"
    assert [call for call in cooker.calls if call[0] != "status"] == [("hold", band(96), 15)]
    # The step the cooker was given runs on; the next one starts from the poll, not retried.
    assert cooker.sent_retries == [0]
    cooker.value = CookerStatus.from_values(WAITING)
    for mode in ("autokeepwarm", "cancel"):
      cooker.calls.clear()
      result = await bridge.run_command(broker, json.dumps(command("stop")).encode())
      assert cooker.calls == [("stop",), ("status",)], result
  finally:
    module.CHAIN_PAUSE = original
