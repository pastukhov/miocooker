# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""Bearer HTTP requests cross the real bridge and encrypted loopback miIO.

Only MQTT publication and the physical cooker are substituted. The adapter,
bridge HTTP API, command guard, profile encoding and UDP client are production
components. Background callbacks are disabled, so the suite stays local.
"""

from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer

from conftest import HOLD_RUNNING, RUNNING, TOKEN, WAITING, make_bridge
from miocooker import web as bridge_web
from miocooker.alice.auth import REDIRECT_URI
from miocooker.alice.config import AliceConfig
from miocooker.alice.server import AUTH, create_app
from miocooker.cooker import Cooker, CookerStatus
from test_web import free_port

ON = "devices.capabilities.on_off"
MODE = "devices.capabilities.mode"
DEVICE_ID = "miocooker-01"


def start_body():
  # The program arrives after on, as a platform may order a combined action.
  return {"payload": {"devices": [{"id": DEVICE_ID, "capabilities": [
    {"type": ON, "state": {"instance": "on", "value": True}},
    {"type": MODE, "state": {"instance": "program", "value": "cereals"}},
  ]}]}}


async def act(client, request_id, body):
  response = await client.post("/v1.0/user/devices/action", json=body,
                               headers={"X-Request-Id": request_id})
  assert response.status == 200
  value = await response.json()
  assert value["request_id"] == request_id
  return value


def outcomes(value):
  return [cap["state"]["action_result"] for cap in value["payload"]["devices"][0]["capabilities"]]


@pytest.fixture
async def stack(tmp_path, fake_cooker):
  fake_cooker.outcomes["get_prop"] = [WAITING]
  cooker = Cooker("127.0.0.1", TOKEN, model="chunmi.cooker.normal2",
                  port=fake_cooker.port, timeout=.03, retries=2)
  bridge, _, broker = make_bridge(web_port=free_port())
  bridge.cooker = cooker
  bridge._reachable = True
  # Seed the same cache as the poll loop, without starting MQTT or the poller.
  await bridge._publish_state(broker, CookerStatus.from_values(WAITING))
  try:
    async with TestServer(bridge_web.create_app(bridge, broker, bridge.config),
                          port=bridge.config.web_port) as local:
      config = AliceConfig(
        public_url="https://cooker.example.com", client_id="private-cooker",
        client_secret="test-client-secret-which-is-never-real", username="owner",
        password_hash="unused-for-trusted-test-login",
        skill_id="11111111-2222-3333-4444-555555555555", callback_token="unused",
        database=tmp_path / "alice.sqlite3", bridge_url=str(local.make_url("")).rstrip("/"),
        allow_start=True,
      )
      async with TestClient(TestServer(create_app(config, background=False))) as client:
        code = client.app[AUTH].issue_code({
          "client_id": config.client_id, "redirect_uri": REDIRECT_URI, "challenge": None,
        })
        response = await client.post("/oauth/token", data={
          "grant_type": "authorization_code", "code": code, "client_id": config.client_id,
          "client_secret": config.client_secret, "redirect_uri": REDIRECT_URI,
        })
        assert response.status == 200
        token = await response.json()
        client.session.headers.update({
          "Authorization": "Bearer " + token["access_token"], "X-Request-Id": "e2e-read",
        })
        yield SimpleNamespace(client=client, fake=fake_cooker, bridge=bridge, broker=broker)
  finally:
    cooker.close()


async def test_oauth_discovery_start_deduplicate_query_and_stop_reach_real_miio(stack):
  response = await stack.client.get("/v1.0/user/devices")
  assert response.status == 200
  description = (await response.json())["payload"]["devices"][0]
  assert description["id"] == DEVICE_ID
  assert description["type"] == "devices.types.cooking.multicooker"
  modes = next(cap for cap in description["capabilities"] if cap["type"] == MODE)
  assert {"value": "cereals"} in modes["parameters"]["modes"]
  # Discovery is a cached HTTP read, not a physical command.
  assert stack.fake.requests == []

  # Fresh guard check returns idle; after set_start the device reports running.
  stack.fake.outcomes["get_prop"] = [WAITING, RUNNING]
  result = await act(stack.client, "e2e-start", start_body())
  assert outcomes(result) == [{"status": "DONE"}, {"status": "DONE"}]
  starts = [request for request in stack.fake.requests if request["method"] == "set_start"]
  assert len(starts) == 1
  profile = bytes.fromhex(starts[0]["params"][0])
  assert profile[:2] == b"\x00\x01"  # jingzhu: regular rice
  assert profile[3:5] == b"\x01\x00"  # the factory duration, one hour
  assert profile[10] & 0x80 == 0  # keep-warm disabled, despite the bridge's saved True
  assert stack.bridge.auto_keep_warm is True  # this is a per-start override

  assert await act(stack.client, "e2e-start", start_body()) == result
  assert len([r for r in stack.fake.requests if r["method"] == "set_start"]) == 1

  response = await stack.client.post("/v1.0/user/devices/query", json={"devices": [{"id": DEVICE_ID}]})
  state = (await response.json())["payload"]["devices"][0]
  assert {"type": ON, "state": {"instance": "on", "value": True}} in state["capabilities"]
  assert {"type": MODE, "state": {"instance": "program", "value": "cereals"}} in state["capabilities"]

  stack.fake.outcomes["get_prop"] = [WAITING]
  stopped = await act(stack.client, "e2e-stop", {"payload": {"devices": [{
    "id": DEVICE_ID, "capabilities": [{"type": ON, "state": {"instance": "on", "value": False}}],
  }]}})
  assert outcomes(stopped) == [{"status": "DONE"}]
  stops = [request for request in stack.fake.requests if request["method"] == "set_func"]
  assert [request["params"] for request in stops] == [["end02"]]
  response = await stack.client.post("/v1.0/user/devices/query", json={"devices": [{"id": DEVICE_ID}]})
  assert (await response.json())["payload"]["devices"][0]["capabilities"] == [
    {"type": ON, "state": {"instance": "on", "value": False}},
  ]


async def test_live_cooker_busy_overrides_idle_http_cache_without_restarting(stack):
  assert stack.bridge.state["mode"] == "waiting"
  stack.fake.outcomes["get_prop"] = [RUNNING]
  result = await act(stack.client, "e2e-raced-start", start_body())
  assert [item["error_code"] for item in outcomes(result)] == ["DEVICE_BUSY", "DEVICE_BUSY"]
  assert [request["method"] for request in stack.fake.requests] == ["get_prop"]
  assert not [r for r in stack.fake.requests if r["method"] in ("set_start", "set_func")]


async def test_unresponsive_udp_cooker_is_protocol_error_even_when_http_bridge_is_up(stack):
  # Hellos still work, but the cooker does not acknowledge get_prop. Cached
  # HTTP state is deliberately still fresh/idle, forcing the live guard check.
  stack.fake.silent = 100
  result = await act(stack.client, "e2e-unreachable", start_body())
  assert [item["error_code"] for item in outcomes(result)] == ["DEVICE_UNREACHABLE", "DEVICE_UNREACHABLE"]
  assert stack.fake.requests and all(r["method"] == "get_prop" for r in stack.fake.requests)
  before = len(stack.fake.requests)
  assert await act(stack.client, "e2e-unreachable", start_body()) == result
  assert len(stack.fake.requests) == before


async def test_ten_programs_and_guarded_sous_vide(stack):
  from miocooker import profiles

  data = await (await stack.client.get("/v1.0/user/devices")).json()
  cooker, duration, reheat, sticky = data["payload"]["devices"]
  assert [reheat["name"], sticky["name"]] == ["Разогрев риса", "Клейкий рис"]
  programs = next(c["parameters"]["modes"] for c in cooker["capabilities"] if c["type"] == MODE)
  assert not {"one", "two"} & {mode["value"] for mode in programs}
  # Every factory program and recipe but the two named devices; vacuum and the multicooker among them.
  assert {mode["value"] for mode in programs} == {
    "cereals", "milk_porridge", "baking", "express", "vacuum", "steam", "boiling", "baby_food", "macaroni",
    "pasta", "pizza", "yogurt", "soup", "preheat", "stewing", "slow_cook", "aspic", "fowl", "sauce",
    "cheesecake", "dessert", "multicooker", "bread", "pilaf"}
  assert duration["name"] == "Время готовки"

  def action(device, kind, instance, value):
    return {"payload": {"devices": [{"id": device, "capabilities": [
      {"type": kind, "state": {"instance": instance, "value": value}}]}]}}

  select = action(DEVICE_ID, MODE, "program", "vacuum")
  temperature = action(DEVICE_ID, "devices.capabilities.range", "temperature", 60)
  duration_choice = action(duration["id"], MODE, "program", "four")
  start = action(DEVICE_ID, ON, "on", True)
  assert outcomes(await act(stack.client, "choose", select)) == [{"status": "DONE"}]
  assert outcomes(await act(stack.client, "temp", temperature)) == [{"status": "DONE"}]
  assert outcomes(await act(stack.client, "incomplete", start))[0]["error_code"] == "HUMAN_INVOLVEMENT_NEEDED"
  assert outcomes(await act(stack.client, "time", duration_choice)) == [{"status": "DONE"}]
  assert stack.fake.requests == []
  stack.fake.outcomes["get_prop"] = [WAITING, RUNNING]
  assert outcomes(await act(stack.client, "cook", start)) == [{"status": "DONE"}]
  assert outcomes(await act(stack.client, "cook", start)) == [{"status": "DONE"}]
  starts = [r for r in stack.fake.requests if r["method"] == "set_start"]
  assert [r["params"] for r in starts] == [[profiles.hold_profile(
    stack.bridge.cooker.group, stack.bridge.config.hold_band(60), 90)]]

@pytest.mark.parametrize("profile", ["refan", "sweet_rice"])
async def test_named_recipe_starts_only_its_profile_on_emulator(stack, profile):
  from miocooker import profiles
  body = {"payload": {"devices": [{"id": DEVICE_ID + "-" + profile, "capabilities": [
    {"type": ON, "state": {"instance": "on", "value": True}}]}]}}
  stack.fake.outcomes["get_prop"] = [WAITING, RUNNING]
  assert outcomes(await act(stack.client, "named", body)) == [{"status": "DONE"}]
  assert outcomes(await act(stack.client, "named", body)) == [{"status": "DONE"}]
  starts = [r for r in stack.fake.requests if r["method"] == "set_start"]
  expected = profiles.profile_hex(stack.bridge.cooker.group, profile)
  assert [r["params"] for r in starts] == [[profiles.sealed(profiles.with_keep_warm(expected, False))]]

@pytest.mark.parametrize("recipe,minutes", [("steam", 20), ("boiling", 10)])
async def test_single_stage_recipe(stack, recipe, minutes):
  body = start_body()
  body["payload"]["devices"][0]["capabilities"][1]["state"]["value"] = recipe
  stack.fake.outcomes["get_prop"] = [WAITING, RUNNING]
  assert outcomes(await act(stack.client, recipe, body)) == [{"status": "DONE"}] * 2
  commands = [r for r in stack.fake.requests if r["method"] == "set_start"]
  assert len(commands) == 1
  packet = bytes.fromhex(commands[0]["params"][0])
  assert packet[:2].hex() == "0103" and packet[3:5] == bytes([0, minutes])


@pytest.mark.parametrize("recipe,water,minutes", [("stewing", 95, 120), ("cheesecake", 90, 90)])
async def test_hold_recipe(stack, recipe, water, minutes):
  # A dish that is a hold starts with its own temperature and time, and reads back under its name.
  from miocooker import profiles
  body = start_body()
  body["payload"]["devices"][0]["capabilities"][1]["state"]["value"] = recipe
  stack.fake.outcomes["get_prop"] = [WAITING, RUNNING]
  assert outcomes(await act(stack.client, recipe, body)) == [{"status": "DONE"}] * 2
  commands = [r for r in stack.fake.requests if r["method"] == "set_start"]
  band = stack.bridge.config.hold_band(water)
  assert [r["params"] for r in commands] == [[profiles.hold_profile(stack.bridge.cooker.group, band, minutes)]]
  await stack.bridge._publish_state(stack.broker, CookerStatus.from_values(HOLD_RUNNING))
  query = await (await stack.client.post("/v1.0/user/devices/query", headers={"X-Request-Id": "q1"}, json={
    "devices": [{"id": DEVICE_ID}]})).json()
  assert [cap["state"]["value"] for cap in query["payload"]["devices"][0]["capabilities"]] == [True, recipe, water]


async def test_multicooker_is_a_hold_with_the_cooks_temperature(stack):
  from miocooker import profiles
  data = await (await stack.client.get("/v1.0/user/devices")).json()
  cooker, duration = data["payload"]["devices"][:2]

  def action(device, kind, instance, value):
    return {"payload": {"devices": [{"id": device, "capabilities": [
      {"type": kind, "state": {"instance": instance, "value": value}}]}]}}

  low, high = stack.bridge.config.water_targets
  assert next(c for c in cooker["capabilities"] if c["type"] == "devices.capabilities.range")["parameters"]["range"] == {
    "min": low, "max": high, "precision": 1}
  assert outcomes(await act(stack.client, "m1", action(DEVICE_ID, MODE, "program", "multicooker"))) == [{"status": "DONE"}]
  assert outcomes(await act(stack.client, "m2", action(DEVICE_ID, "devices.capabilities.range", "temperature", 80))) == [{"status": "DONE"}]
  # Outside the range of the water is refused before anything is sent.
  assert outcomes(await act(stack.client, "m2b", action(DEVICE_ID, "devices.capabilities.range", "temperature", high + 1)))[0]["error_code"] == "INVALID_VALUE"
  assert outcomes(await act(stack.client, "m3", action(duration["id"], MODE, "program", "three"))) == [{"status": "DONE"}]
  stack.fake.outcomes["get_prop"] = [WAITING, RUNNING]
  assert outcomes(await act(stack.client, "m4", action(DEVICE_ID, ON, "on", True))) == [{"status": "DONE"}]
  commands = [r for r in stack.fake.requests if r["method"] == "set_start"]
  band = stack.bridge.config.hold_band(80)
  assert [r["params"] for r in commands] == [[profiles.hold_profile(stack.bridge.cooker.group, band, 60)]]


async def test_recipe_in_steps(stack):
  body = start_body()
  body["payload"]["devices"][0]["capabilities"][1]["state"]["value"] = "pilaf"
  stack.fake.outcomes["get_prop"] = [WAITING, RUNNING]
  assert outcomes(await act(stack.client, "pilaf", body)) == [{"status": "DONE"}] * 2
  commands = [r for r in stack.fake.requests if r["method"] == "set_start"]
  from miocooker import profiles
  band = stack.bridge.config.hold_band(96)
  assert [r["params"] for r in commands] == [[profiles.hold_profile(stack.bridge.cooker.group, band, 15)]]
