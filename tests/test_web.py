# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""The web interface: what it serves, whom it answers and how commands reach the cooker."""

import asyncio
import ipaddress
import socket
from types import SimpleNamespace

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer

from miocooker import profiles
from miocooker import service
from miocooker import web as interface
from miocooker.cooker import CookerStatus
from conftest import RUNNING, StubCooker, make_bridge

GROUP = profiles.group_for_model(None)
PROGRAMS = list(profiles.PROFILES[GROUP])


def free_port() -> int:
  with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
    probe.bind(("127.0.0.1", 0))
    return probe.getsockname()[1]


def origin(port: int) -> dict:
  """What the page itself sends: its own origin and JSON."""
  return {"Origin": f"http://127.0.0.1:{port}", "Content-Type": "application/json"}


@pytest.fixture
async def panel():
  """A client for the interface over a bridge with the stub cooker."""
  bridge, cooker, broker = make_bridge(web_port=free_port())
  client = TestClient(TestServer(interface.create_app(bridge, broker, bridge.config), port=bridge.config.web_port))
  await client.start_server()
  assert client.port == bridge.config.web_port
  yield SimpleNamespace(client=client, bridge=bridge, cooker=cooker, broker=broker,
                        headers=origin(client.port))
  await client.close()


async def test_page_and_assets(panel):
  response = await panel.client.get("/")
  assert (response.status, response.content_type) == (200, "text/html")
  page = await response.text()
  assert "Мультиварка" in page and 'action="http' not in page
  assert response.headers["Cache-Control"] == "no-store"
  assert response.headers["Content-Security-Policy"].startswith("default-src 'self'")
  assert response.headers["X-Content-Type-Options"] == "nosniff"
  # The stylesheet reaches the coil by class: without it the winding paints as a black disc.
  assert 'class="winding"' in page
  assert ".coil .winding path" in await (await panel.client.get("/style.css")).text()
  for name, kind in (
    ("app.js", "text/javascript"), ("style.css", "text/css"),
    ("golos-text-cyrillic.woff2", "font/woff2"), ("golos-text-latin.woff2", "font/woff2"),
  ):
    response = await panel.client.get("/" + name)
    assert (response.status, response.content_type) == (200, kind), name
    assert len(await response.read()) > 1000
  # Only the files of the page leave the package.
  for path in ("/Golos-Text-OFL.txt", "/data/profiles.json", "/config.toml", "/../pyproject.toml"):
    assert (await panel.client.get(path)).status == 404, path


async def test_state(panel):
  view = await (await panel.client.get("/api/state")).json()
  assert (view["name"], view["language"], view["model"]) == ("Мультиварка", "ru", None)
  assert (view["reachable"], view["state"]) == (None, None)
  assert [program["id"] for program in view["programs"]] == PROGRAMS
  # The times come from the profile header; a fixed program offers no range.
  assert view["programs"][1] == {
    "id": "kuaizhu", "name": "Рис (быстрый)", "description": "40 минут, быстрый рецепт",
    "minutes": 40, "minutes_min": 0, "minutes_max": 0, "duration": "40 минут", "duration_range": None,
  }
  assert view["programs"][2] == {
    "id": "zhuzhou", "name": "Каша", "description": "Каша на медленном огне, 40 минут – 4 часа",
    "minutes": 90, "minutes_min": 40, "minutes_max": 240, "duration": "1 час 30 минут",
    "duration_range": "от 40 минут до 4 часов",
  }

  # The state of the last poll appears without asking the cooker again.
  panel.cooker.value = CookerStatus.from_values(RUNNING)
  published = await panel.bridge._publish_state(panel.broker, panel.cooker.value)
  panel.bridge._reachable = True
  response = await panel.client.get("/api/state")
  view = await response.json()
  assert (view["reachable"], view["state"]) == (True, published)
  assert view["state"]["remaining"] == 39 and view["state"]["stage_label"] == "Клейстеризация"
  assert ("status",) not in panel.cooker.calls[1:]
  # Nothing secret travels to the browser.
  body = await response.text()
  assert panel.bridge.config.cooker_token not in body


async def test_english_labels():
  bridge, cooker, broker = make_bridge(language="en", web_port=free_port())
  client = TestClient(TestServer(interface.create_app(bridge, broker, bridge.config), port=bridge.config.web_port))
  await client.start_server()
  try:
    view = await (await client.get("/api/state")).json()
    assert view["language"] == "en"
    assert view["programs"][1]["name"] == "Kuaizhu"
    assert view["programs"][5]["duration_range"] == "6–12 hours"
    assert view["programs"][2]["duration"] == "1 hour 30 minutes"
  finally:
    await client.close()


async def test_only_the_listened_address_is_answered(panel):
  port = panel.client.port
  for host in (f"evil.example:{port}", f"127.0.0.1:{port + 1}", "127.0.0.1:80", f"localhost.evil.example:{port}"):
    response = await panel.client.get("/api/state", headers={"Host": host})
    assert response.status == 403, host
    # Refusals carry the protective headers too.
    assert response.headers["X-Content-Type-Options"] == "nosniff"
  assert (await panel.client.get("/", headers={"Host": f"localhost:{port}"})).status == 200
  assert (await panel.client.get("/", headers={"Host": f"LOCALHOST:{port}"})).status == 200
  assert (await panel.client.post("/api/command", json={"action": "stop"}, headers=panel.headers)).status == 200


async def test_wildcard_bind_answers_addresses_but_not_names():
  bridge, cooker, broker = make_bridge(web_host="0.0.0.0", web_port=free_port())
  client = TestClient(TestServer(interface.create_app(bridge, broker, bridge.config), port=bridge.config.web_port))
  await client.start_server()
  try:
    port = client.port
    for host in (f"192.0.2.10:{port}", f"127.0.0.1:{port}", f"localhost:{port}"):
      assert (await client.get("/", headers={"Host": host})).status == 200, host
    for host in (f"cooker.local:{port}", f"evil.example:{port}", f"192.0.2.10:{port + 1}"):
      assert (await client.get("/", headers={"Host": host})).status == 403, host
  finally:
    await client.close()


def test_host_rule():
  loopback, any4, any6 = (ipaddress.ip_address(value) for value in ("127.0.0.1", "0.0.0.0", "::"))
  assert interface.host_allowed("127.0.0.1:8098", loopback, 8098)
  assert interface.host_allowed("localhost:8098", loopback, 8098)
  assert interface.host_allowed("127.0.0.1", loopback, 8098)  # no port given
  assert interface.host_allowed("192.168.0.66:8098", any4, 8098)
  assert interface.host_allowed("[::1]:8098", any6, 8098)
  assert not interface.host_allowed("127.0.0.1:8098", ipaddress.ip_address("192.168.0.66"), 8098)
  for host in ("", "evil.example:8098", "127.0.0.1:99999", "user@127.0.0.1:8098", "127.0.0.1:8098/x",
               "127.0.0.1:8098?"):
    assert not interface.host_allowed(host, loopback, 8098), host


async def test_commands_reach_the_cooker_and_mqtt(panel):
  response = await panel.client.post("/api/command", json={"action": "start", "profile": "kuaizhu"},
                                     headers=panel.headers)
  assert response.status == 200
  assert response.content_type == "application/json"
  body = await response.json()
  assert body["status"] == "ok" and body["state"]["mode"] == "autokeepwarm"
  # The state read after the command also fetches the temperature curve while the cooker is busy.
  assert [call[0] for call in panel.cooker.calls] == ["start", "status", "history"]
  # The result is the same document MQTT scripts receive.
  result = panel.broker.to(panel.bridge.topics.result)[0]
  assert result["action"] == "start" and result["ok"] is True and result["state"] == body["state"]
  response = await panel.client.post("/api/command", json={"action": "stop"}, headers=panel.headers)
  assert (await response.json())["status"] == "ok"
  assert [call[0] for call in panel.cooker.calls] == ["start", "status", "history", "stop", "status", "history"]


async def test_another_duration_within_the_program(panel):
  url, headers = "/api/command", panel.headers
  response = await panel.client.post(url, json={"action": "start", "profile": "zhuzhou", "minutes": 120}, headers=headers)
  assert (response.status, (await response.json())["status"]) == (200, "ok")
  assert panel.cooker.calls[0] == ("start", profiles.profile_hex(GROUP, "zhuzhou"), 120)
  panel.cooker.calls.clear()
  # Outside what the program allows, for a program with a fixed time, or not a whole number.
  for command in (
    {"action": "start", "profile": "zhuzhou", "minutes": 300},
    {"action": "start", "profile": "zhuzhou", "minutes": 39},
    {"action": "start", "profile": "kuaizhu", "minutes": 40},
    {"action": "start", "profile": "zhuzhou", "minutes": "120"},
    {"action": "start", "profile": "zhuzhou", "minutes": 120.0},
    {"action": "start", "profile": "zhuzhou", "minutes": True},
    {"action": "stop", "minutes": 120},
  ):
    response = await panel.client.post(url, json=command, headers=headers)
    assert (response.status, await response.json()) == (400, {"status": "invalid_command"}), command
  assert panel.cooker.calls == []


async def test_commands_from_elsewhere_are_refused(panel):
  url, headers = "/api/command", panel.headers
  assert (await panel.client.post(url, json={"action": "stop"})).status == 403
  foreign = {**headers, "Origin": "http://evil.example"}
  assert (await panel.client.post(url, json={"action": "stop"}, headers=foreign)).status == 403
  form = {**headers, "Content-Type": "text/plain"}
  assert (await panel.client.post(url, data="action=stop", headers=form)).status == 415
  oversized = '{"action": "' + "x" * 5000
  response = await panel.client.post(url, data=oversized, headers=headers)
  assert response.status == 413 and response.headers["X-Content-Type-Options"] == "nosniff"
  assert panel.cooker.calls == []


async def test_only_built_in_programs_start(panel):
  group = profiles.group_for_model(None)
  foreign = next(program for program in profiles.PROGRAMS if program not in profiles.PROFILES[group])
  commands = [
    {"action": "raw", "method": "get_prop", "params": ["all"]},
    {"action": "status"},
    {"action": "start"},
    {"action": "start", "profile": "no-such-program"},
    {"action": "start", "profile": foreign},
    {"action": "start", "profile": "a" * 228},
    {"action": "start", "profile_hex": "b" * 228},
    {"action": "start", "profile": "kuaizhu", "request_id": "x"},
    {"action": "stop", "profile": "kuaizhu"},
    {"action": None},
  ]
  for command in commands:
    response = await panel.client.post("/api/command", json=command, headers=panel.headers)
    assert response.status == 400, command
    assert await response.json() == {"status": "invalid_command"}, command
  assert panel.cooker.calls == []


async def test_failures_are_named(panel):
  url, headers = "/api/command", panel.headers
  panel.bridge._reachable = False
  response = await panel.client.post(url, json={"action": "start", "profile": "kuaizhu"}, headers=headers)
  assert (response.status, await response.json()) == (503, {"status": "unreachable"})
  assert panel.cooker.calls == []
  panel.bridge._reachable = True
  panel.cooker.fail = True
  response = await panel.client.post(url, json={"action": "start", "profile": "kuaizhu"}, headers=headers)
  assert response.status == 502
  assert await response.json() == {"status": "failed", "error": "192.0.2.10 did not answer set_start"}
  assert panel.broker.to(panel.bridge.topics.result)[-1]["ok"] is False


async def test_commands_take_turns():
  class Slow(StubCooker):
    async def start(self, program, minutes=None):
      await asyncio.sleep(0.05)
      self.calls.append(("start", program, minutes))
      return program

  bridge, cooker, broker = make_bridge(web_port=free_port())
  cooker = bridge.cooker = Slow()
  client = TestClient(TestServer(interface.create_app(bridge, broker, bridge.config), port=bridge.config.web_port))
  await client.start_server()
  try:
    replies = await asyncio.gather(*(
      client.post("/api/command", json={"action": "start", "profile": program}, headers=origin(client.port))
      for program in ("kuaizhu", "jingzhu")
    ))
    assert [reply.status for reply in replies] == [200, 200]
    # Serialized, also with what arrives over MQTT.
    mqtt = asyncio.create_task(bridge.run_command(broker, b'{"action":"stop"}'))
    web = asyncio.create_task(client.post("/api/command", json={"action": "start", "profile": "cake"},
                                          headers=origin(client.port)))
    await asyncio.gather(mqtt, web)
    names = [call[1] for call in cooker.calls if call[0] == "start"]
    assert len(names) == 3 and len(set(names)) == 3
    assert ("stop",) in cooker.calls
  finally:
    await client.close()


async def test_a_command_outlives_the_request_but_not_the_bridge(monkeypatch):
  monkeypatch.setattr(interface, "COMMAND_WAIT", 0.2)
  bridge, cooker, broker = make_bridge(web_port=free_port())

  class Stuck(StubCooker):
    ended = False

    async def start(self, program, minutes=None):
      try:
        await asyncio.sleep(30)
      finally:
        self.ended = True

  cooker = bridge.cooker = Stuck()
  serving = asyncio.create_task(interface.serve(bridge, broker, bridge.config))
  try:
    async with aiohttp.ClientSession() as session:
      for _ in range(50):
        try:
          await session.get(f"http://127.0.0.1:{bridge.config.web_port}/api/state")
          break
        except aiohttp.ClientError:
          await asyncio.sleep(0.02)
      response = await session.post(
        f"http://127.0.0.1:{bridge.config.web_port}/api/command",
        json={"action": "start", "profile": "kuaizhu"}, headers=origin(bridge.config.web_port),
      )
      assert (response.status, await response.json()) == (504, {"status": "timeout"})
      await asyncio.sleep(0.05)
      assert cooker.ended is False  # the command keeps running for MQTT to see its result
  finally:
    serving.cancel()
    with pytest.raises(asyncio.CancelledError):
      await serving
  assert cooker.ended is True


async def test_a_busy_port_switches_the_interface_off(caplog):
  bridge, cooker, broker = make_bridge(web_port=free_port())
  with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as holder:
    holder.bind(("127.0.0.1", bridge.config.web_port))
    holder.listen(1)
    serving = asyncio.create_task(interface.serve(bridge, broker, bridge.config))
    assert await asyncio.wait_for(serving, 2) is None  # returns instead of failing the bridge
  assert "Web interface is off" in caplog.text


async def test_the_bridge_serves_the_page_only_when_enabled(monkeypatch):
  started = []

  async def fake_serve(bridge, broker, config):
    started.append(config.web_port)
    await asyncio.Event().wait()

  monkeypatch.setattr(service, "serve", fake_serve)
  for enabled in (True, False):
    bridge, cooker, broker = make_bridge(web_enabled=enabled, web_port=free_port())
    monkeypatch.setattr(service, "Broker", lambda config, topics, discovery: broker)
    monkeypatch.setattr(bridge, "_identify", lambda: asyncio.sleep(0, result="miocooker_test"))
    running = asyncio.create_task(bridge.run())
    await asyncio.sleep(0.05)
    running.cancel()
    # The bridge ends when cancelled; the command line turns that into a clean exit.
    with pytest.raises(asyncio.CancelledError):
      await running
  assert len(started) == 1  # only the enabled bridge started serving
