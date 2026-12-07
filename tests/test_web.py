# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""The web interface: what it serves, whom it answers and how commands reach the cooker."""

import asyncio
import ipaddress
import json
import socket
from dataclasses import replace
from types import SimpleNamespace

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer

from miocooker import profiles
from miocooker import service
from miocooker import web as interface
from miocooker.cooker import CookerStatus
from conftest import HOLD_RUNNING, RUNNING, StubCooker, make_bridge
from fake_xiaomi import PNG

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
  # The temperature of a hold has a field of its own, shown only for that choice.
  assert 'id="temperature-field" hidden' in page and 'id="temperature" inputmode="numeric"' in page
  # So has a later start, shown only for the programs the cooker schedules.
  assert 'id="delay-field" hidden' in page and 'id="delay" inputmode="numeric"' in page
  # And keeping warm afterwards: a saved setting of the gateway, offered for the programs that may end in it.
  assert 'id="warmth-field" hidden' in page and '<select id="warmth"' in page
  # The sign-in of a first start stands in for the controls until a cooker is found.
  assert 'id="setup" hidden' in page and '<img id="setup-code"' in page
  # Under the buttons, the dish of the chosen program, shown once a program is chosen.
  assert 'id="recipe" aria-labelledby="recipe-title" hidden' in page and '<ol class="steps" id="steps">' in page
  assert ".recipe" in await (await panel.client.get("/style.css")).text()
  assert ".coil .winding path" in await (await panel.client.get("/style.css")).text()
  for name, kind in (
    ("app.js", "text/javascript"), ("style.css", "text/css"),
    ("golos-text-cyrillic.woff2", "font/woff2"), ("golos-text-latin.woff2", "font/woff2"),
  ):
    response = await panel.client.get("/" + name)
    assert (response.status, response.content_type) == (200, kind), name
    assert len(await response.read()) > 1000
  # Only the files of the page leave the package.
  for path in ("/Golos-Text-OFL.txt", "/data/profiles.json", "/config.toml", "/../pyproject.toml",
               "/api/setup/code"):
    assert (await panel.client.get(path)).status == 404, path
  # The sign-in is served only while no cooker is configured.
  assert (await panel.client.post("/api/setup", json={}, headers=panel.headers)).status == 404


async def test_state(panel):
  view = await (await panel.client.get("/api/state")).json()
  assert (view["name"], view["language"], view["model"]) == ("Мультиварка", "ru", None)
  assert (view["reachable"], view["state"]) == (None, None)
  assert [program["id"] for program in view["programs"]] == (
    PROGRAMS + ["hold"] + list(profiles.HOLD_RECIPES) + list(profiles.CHAIN_RECIPES))
  # The constant-temperature hold comes after the built-in programs, with what it takes: the water from 32
  # to 97 °C is the sensor's own range through the correction. The time and the temperature the page fills in
  # are those of its dish.
  assert view["programs"][len(PROGRAMS)] == {
    "id": "hold", "name": "Су-вид", "description": "Продукт в пакете готовится в воде при точной температуре",
    "minutes": 90, "temperature": 63, "temperature_min": 32, "temperature_max": 97, "minutes_min": 1,
    "minutes_max": 720,
  }
  # Then the dishes that are a hold: their water temperature and time; the multicooker's are the cook's.
  assert view["programs"][len(PROGRAMS) + 1] == {
    "id": "stewing", "name": "Тушение", "description": "Мясо, птица, овощи и рагу: долгое тушение",
    "minutes": 120, "duration": "2 часа", "temperature_min": 95, "temperature_max": 95, "temperature": 95,
    "minutes_min": 1, "minutes_max": 720, "schedule": False, "warm_after": False,
  }
  # Then the recipes in steps: the time of all their steps together, and nothing else to set.
  assert view["programs"][-2:] == [{
    "id": "bread", "name": "Хлеб", "description": "Тесто подходит час, затем хлеб печётся 50 минут",
    "minutes": 110, "minutes_min": 110, "minutes_max": 110, "duration": "1 час 50 минут",
    "schedule": False, "warm_after": False,
  }, {
    "id": "pilaf", "name": "Плов", "description": "15 минут кипит, затем полчаса томится при 85 °C",
    "minutes": 45, "minutes_min": 45, "minutes_max": 45, "duration": "45 минут", "schedule": False, "warm_after": False,
  }]
  multicooker = view["programs"][-3]
  assert (multicooker["id"], multicooker["temperature_min"], multicooker["temperature_max"], multicooker["temperature"]) == (
    "multicooker", 32, 97, 90)
  assert view["hold_running"] is None
  # The times come from the profile header; a fixed program offers no range.
  assert view["programs"][1] == {
    "id": "kuaizhu", "name": "Рис (быстрый)", "description": "Тот же рис, но быстрее: 40 минут вместо часа",
    "minutes": 40, "minutes_min": 0, "minutes_max": 0, "duration": "40 минут", "duration_range": None,
    "schedule": True, "warm_after": True,
  }
  assert view["programs"][2] == {
    "id": "zhuzhou", "name": "Каша", "description": "Рисовая каша, густая или жидкая",
    "minutes": 90, "minutes_min": 40, "minutes_max": 240, "duration": "1 час 30 минут",
    "duration_range": "от 40 минут до 4 часов", "schedule": True, "warm_after": True,
  }
  # Rice, porridge, reheating, boiling and the like may be started later; cake, yoghurt, pizza, the hold
  # recipes and keeping warm may not.
  started_later = ["jingzhu", "kuaizhu", "zhuzhou", "refan", "cooking", "sweet_rice", "steam", "boiling", "baby_food", "macaroni", "pasta"]
  assert [program["id"] for program in view["programs"] if program.get("schedule")] == started_later
  # The same ones may end in the cooker keeping the dish warm, where the page offers its saved setting.
  assert [program["id"] for program in view["programs"] if program.get("warm_after")] == started_later
  assert view["auto_keep_warm"] is True  # on until the page switches it

  # The state of the last poll appears without asking the cooker again.
  panel.cooker.value = CookerStatus.from_values(RUNNING)
  published = await panel.bridge._publish_state(panel.broker, panel.cooker.value)
  panel.bridge._reachable = True
  response = await panel.client.get("/api/state")
  view = await response.json()
  assert (view["reachable"], view["state"]) == (True, published)
  assert view["state"]["remaining"] == 39 and view["state"]["stage_label"] == "Клейстеризация"
  assert ("status",) not in panel.cooker.calls[1:]
  # A hold the bridge started is named while the cooker runs it.
  panel.bridge._hold = {"temperature": 57, "minutes": 90}
  panel.cooker.value = CookerStatus.from_values(HOLD_RUNNING)
  published = await panel.bridge._publish_state(panel.broker, panel.cooker.value)
  view = await (await panel.client.get("/api/state")).json()
  assert (view["hold_running"], view["state"]["target"], view["state"]["temperature"]) == (
    {"temperature": 57, "minutes": 90}, 57, 60,
  )
  # Nothing secret travels to the browser.
  body = await response.text()
  assert panel.bridge.config.cooker_token not in body


async def test_the_dishes_of_the_bowl(panel):
  # Asked for apart from the state: every program the page offers, in its amounts for the bowl.
  response = await panel.client.get("/api/recipes")
  assert (response.status, response.content_type, response.headers["Cache-Control"]) == (
    200, "application/json", "no-store")
  book = await response.json()
  view = await (await panel.client.get("/api/state")).json()
  assert (book["language"], book["bowl_litres"], book["bowl"]) == ("ru", 3.0, "на чашу 3 л")
  assert list(book["recipes"]) == [program["id"] for program in view["programs"]]
  assert book["recipes"]["stewing"] == {
    "title": "Говядина, тушённая с овощами", "servings": "4 порции",
    "ingredients": [
      {"name": "Говядина (лопатка или грудинка)", "note": "кубиками по 3 см", "amount": "700 г"},
      {"name": "Морковь", "note": "кружками", "amount": "2 шт."},
      {"name": "Лук репчатый", "note": "полукольцами", "amount": "2 шт."},
      {"name": "Томатная паста", "note": None, "amount": "1 ст. л."},
      {"name": "Вода или бульон", "note": "горячие", "amount": "500 мл"},
      {"name": "Растительное масло", "note": None, "amount": "2 ст. л."},
      {"name": "Лавровый лист", "note": None, "amount": "1 лист"},
      {"name": "Соль", "note": None, "amount": "по вкусу"},
    ],
    "steps": [
      "Обжарьте мясо в масле до корочки, добавьте лук и морковь, через 5 минут — томатную пасту. "
      "Можно обойтись и без обжарки.",
      "Переложите всё в чашу, залейте горячей водой так, чтобы она едва покрывала мясо, добавьте соль и лавровый лист.",
      "Закройте крышку и нажмите «Запустить»: 2 часа при 95 °C.",
    ],
    "note": None,
  }
  assert (book["recipes"]["jingzhu"]["note"], book["recipes"]["baowen"]["servings"]) == (
    "В чашу 3 л входит до 5 стаканов риса. Для суши и роллов так же варят круглозёрный рис.", None)


async def test_a_bigger_bowl_takes_more():
  # The volume of the bowl is a setting: the grams and the millilitres follow it, and the page says which bowl.
  bridge, cooker, broker = make_bridge(bowl_litres=4, web_port=free_port())
  client = TestClient(TestServer(interface.create_app(bridge, broker, bridge.config), port=bridge.config.web_port))
  await client.start_server()
  try:
    book = await (await client.get("/api/recipes")).json()
    assert (book["bowl_litres"], book["bowl"]) == (4.0, "на чашу 4 л")
    assert (book["recipes"]["stewing"]["ingredients"][0]["amount"], book["recipes"]["stewing"]["servings"]) == (
      "925 г", "5 порций")
    assert book["recipes"]["jingzhu"]["note"].startswith("В чашу 4 л входит до 8 стаканов риса.")
    # The water eggs boil in is the same, and the hold's dish is the same.
    assert book["recipes"]["boiling"]["ingredients"][1]["amount"] == "1000 мл"
  finally:
    await client.close()


async def test_no_dishes_without_a_cooker_or_for_the_pressure_models(setup_panel, panel):
  # While the page signs in there is nothing to cook from; the pressure models offer no hold and its dishes.
  assert await (await setup_panel.client.get("/api/recipes")).json() == {
    "language": "ru", "bowl_litres": 3.0, "bowl": "на чашу 3 л", "recipes": {}}
  panel.cooker.model = "chunmi.cooker.press1"
  book = await (await panel.client.get("/api/recipes")).json()
  assert "quick_rice" in book["recipes"] and "hold" not in book["recipes"] and "pilaf" not in book["recipes"]


async def test_no_hold_for_pressure_models(panel):
  # Their yoghurt packet is laid out another way, so the choice is not offered at all.
  panel.cooker.model = "chunmi.cooker.press1"
  view = await (await panel.client.get("/api/state")).json()
  assert "hold" not in [program["id"] for program in view["programs"]]
  assert "quick_rice" in [program["id"] for program in view["programs"]]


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
    assert view["programs"][len(PROGRAMS)]["name"] == "Sous-vide"
    assert view["programs"][-3]["name"] == "Multicooker"
    assert view["programs"][-1]["name"] == "Pilaf"
    assert view["programs"][-3]["description"] == "Your own recipe: your temperature and time"
    assert view["programs"][len(PROGRAMS)]["description"] == "Food in a bag cooked in water at an exact temperature"
    # The dishes follow the language of the page.
    book = await (await client.get("/api/recipes")).json()
    assert (book["language"], book["bowl"], book["recipes"]["stewing"]["title"]) == (
      "en", "for a 3 L bowl", "Beef stewed with vegetables")
    assert (book["recipes"]["stewing"]["servings"], book["recipes"]["stewing"]["steps"][-1]) == (
      "4 servings", "Close the lid and press Start: 2 hours at 95 °C.")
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
  # The temperature travels in the status read after the command; the curve is not asked for.
  assert [call[0] for call in panel.cooker.calls] == ["start", "status"]
  # The result is the same document MQTT scripts receive.
  result = panel.broker.to(panel.bridge.topics.result)[0]
  assert result["action"] == "start" and result["ok"] is True and result["state"] == body["state"]
  response = await panel.client.post("/api/command", json={"action": "stop"}, headers=panel.headers)
  assert (await response.json())["status"] == "ok"
  assert [call[0] for call in panel.cooker.calls] == ["start", "status", "stop", "status"]


async def test_a_hold_from_the_page(panel):
  url, headers = "/api/command", panel.headers
  response = await panel.client.post(url, json={"action": "hold", "temperature": 60, "minutes": 90}, headers=headers)
  assert (response.status, (await response.json())["status"]) == (200, "ok")
  # The bridge holds the sensor below the water.
  assert panel.cooker.calls[0] == ("hold", 54, 90)
  assert panel.bridge.hold == {"temperature": 60, "minutes": 90}
  view = await (await panel.client.get("/api/state")).json()
  assert view["hold_running"] == {"temperature": 60, "minutes": 90}
  panel.cooker.calls.clear()
  low, high = panel.bridge.config.water_targets
  for command in (
    {"action": "hold"},
    {"action": "hold", "temperature": 60},
    {"action": "hold", "temperature": 60, "minutes": 90, "profile": "kuaizhu"},
    {"action": "hold", "temperature": "60", "minutes": 90},
    {"action": "hold", "temperature": 60.0, "minutes": 90},
    {"action": "hold", "temperature": True, "minutes": 90},
    {"action": "hold", "temperature": low - 1, "minutes": 90},  # the sensor would stay below 30
    {"action": "hold", "temperature": high + 1, "minutes": 90},  # and here above 85
    {"action": "hold", "temperature": 60, "minutes": 0},
    {"action": "hold", "temperature": 60, "minutes": 721},
  ):
    response = await panel.client.post(url, json=command, headers=headers)
    assert (response.status, await response.json()) == (400, {"status": "invalid_command"}), command
  assert panel.cooker.calls == []


async def test_the_hold_follows_the_configured_sensor_line():
  # Without the correction of the sensor the water is the sensor: the field and the command follow.
  bridge, cooker, broker = make_bridge(web_port=free_port(), sensor_slope=1, sensor_intercept=0)
  client = TestClient(TestServer(interface.create_app(bridge, broker, bridge.config), port=bridge.config.web_port))
  await client.start_server()
  try:
    view = await (await client.get("/api/state")).json()
    assert (view["programs"][-3]["temperature_min"], view["programs"][-3]["temperature_max"]) == (30, 85)
    for temperature, status in ((60, 200), (29, 400), (86, 400)):
      response = await client.post(
        "/api/command", json={"action": "hold", "temperature": temperature, "minutes": 90}, headers=origin(client.port),
      )
      assert response.status == status, temperature
    # The two refused ones reach nothing; the accepted one refreshes the state afterwards.
    assert [call for call in cooker.calls if call[0] == "hold"] == [("hold", 60, 90)]
    assert cooker.calls[1:] == [("status",)]
  finally:
    await client.close()


async def test_another_duration_within_the_program(panel):
  url, headers = "/api/command", panel.headers
  response = await panel.client.post(url, json={"action": "start", "profile": "zhuzhou", "minutes": 120}, headers=headers)
  assert (response.status, (await response.json())["status"]) == (200, "ok")
  assert panel.cooker.calls[0] == ("start", profiles.profile_hex(GROUP, "zhuzhou"), 120, None, True)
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


async def test_a_later_start_from_the_page(panel):
  url, headers = "/api/command", panel.headers
  response = await panel.client.post(url, json={"action": "start", "profile": "kuaizhu", "delay": 120}, headers=headers)
  body = await response.json()
  assert (response.status, body["status"]) == (200, "ok")
  # The page gets the cooker waiting for the start and the time the dish is ready, counted from the stub's noon.
  assert (body["state"]["mode"], body["state"]["ready_time"]) == ("precook", "14:40")
  assert panel.cooker.calls[0] == ("start", profiles.profile_hex(GROUP, "kuaizhu"), None, 120, True)
  panel.cooker.calls.clear()
  # Only a program the cooker schedules takes a later start, as a whole number of minutes.
  for command in (
    {"action": "start", "profile": "cake", "delay": 120},
    {"action": "start", "profile": "kuaizhu", "delay": "120"},
    {"action": "start", "profile": "kuaizhu", "delay": 120.0},
    {"action": "start", "profile": "kuaizhu", "delay": True},
    {"action": "start", "profile": "kuaizhu", "delay": 0},
    {"action": "stop", "delay": 120},
  ):
    response = await panel.client.post(url, json=command, headers=headers)
    assert (response.status, await response.json()) == (400, {"status": "invalid_command"}), command
  assert panel.cooker.calls == []


async def test_keeping_warm_afterwards_from_the_page(panel):
  url, headers = "/api/command", panel.headers
  path = panel.bridge.config.settings_path
  # A start carries what the page shows: here a cooking program that ends without keeping warm.
  response = await panel.client.post(
    url, json={"action": "start", "profile": "cooking", "auto_keep_warm": False}, headers=headers,
  )
  body = await response.json()
  assert (response.status, body["status"], body["auto_keep_warm"]) == (200, "ok", False)
  assert bytes.fromhex(panel.broker.to(panel.bridge.topics.result)[0]["profile"])[10] & 0x80 == 0
  panel.cooker.calls.clear()
  # Switched from the page: saved at once and named in the view, for every program alike.
  response = await panel.client.post(url, json={"action": "settings", "auto_keep_warm": False}, headers=headers)
  assert (response.status, await response.json()) == (200, {"status": "ok", "state": None, "auto_keep_warm": False})
  assert json.loads(path.read_text(encoding="utf-8")) == {"auto_keep_warm": False}
  assert panel.cooker.calls == []  # the setting is the gateway's own
  view = await (await panel.client.get("/api/state")).json()
  assert view["auto_keep_warm"] is False
  # The cooker is not needed for it: while it is away the setting changes all the same.
  panel.bridge._reachable = False
  response = await panel.client.post(url, json={"action": "settings", "auto_keep_warm": True}, headers=headers)
  assert (response.status, (await response.json())["auto_keep_warm"]) == (200, True)
  assert json.loads(path.read_text(encoding="utf-8")) == {"auto_keep_warm": True}
  panel.bridge._reachable = True
  # Only true or false, and only for a program that may keep warm.
  for command in (
    {"action": "settings"},
    {"action": "settings", "auto_keep_warm": "false"},
    {"action": "settings", "auto_keep_warm": 0},
    {"action": "settings", "auto_keep_warm": True, "profile": "kuaizhu"},
    {"action": "start", "profile": "cake", "auto_keep_warm": True},
    {"action": "start", "profile": "kuaizhu", "auto_keep_warm": "false"},
    {"action": "start", "profile": "kuaizhu", "auto_keep_warm": 1},
    {"action": "hold", "auto_keep_warm": True, "temperature": 60, "minutes": 90},
    {"action": "stop", "auto_keep_warm": True},
  ):
    response = await panel.client.post(url, json=command, headers=headers)
    assert (response.status, await response.json()) == (400, {"status": "invalid_command"}), command
  assert panel.cooker.calls == [] and json.loads(path.read_text(encoding="utf-8")) == {"auto_keep_warm": True}
  # Another page cannot switch it.
  foreign = {**headers, "Origin": "http://evil.example"}
  response = await panel.client.post(url, json={"action": "settings", "auto_keep_warm": False}, headers=foreign)
  assert response.status == 403 and json.loads(path.read_text(encoding="utf-8")) == {"auto_keep_warm": True}
  # A gateway that cannot save the choice names the failure and keeps what was saved.
  panel.bridge.config = replace(panel.bridge.config, settings_path=path.parent / "missing" / "settings.json")
  response = await panel.client.post(url, json={"action": "settings", "auto_keep_warm": False}, headers=headers)
  assert (response.status, await response.json()) == (
    502, {"status": "failed", "error": "The setting cannot be saved to settings.json (FileNotFoundError)"},
  )
  assert panel.bridge.auto_keep_warm is True and json.loads(path.read_text(encoding="utf-8")) == {"auto_keep_warm": True}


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
    {"action": "start", "profile": "hold"},  # the hold is its own action with its parameters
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
    async def start(self, program, minutes=None, *, delay=None, now=None, auto_keep_warm=None):
      await asyncio.sleep(0.05)
      self.calls.append(("start", program, minutes, delay))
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

    async def start(self, program, minutes=None, *, delay=None, now=None, auto_keep_warm=None):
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
    monkeypatch.setattr(service, "Broker", lambda config, topics, discovery, *, metrics: broker)
    monkeypatch.setattr(bridge, "_identify", lambda: asyncio.sleep(0, result="miocooker_test"))
    running = asyncio.create_task(bridge.run())
    await asyncio.sleep(0.05)
    running.cancel()
    # The bridge ends when cancelled; the command line turns that into a clean exit.
    with pytest.raises(asyncio.CancelledError):
      await running
  assert len(started) == 1  # only the enabled bridge started serving


@pytest.fixture
async def setup_panel(tmp_path, fake_endpoints, fake_xiaomi, rice_cooker, lan):
  """The interface over a bridge that has no cooker and signs in from the page."""
  fake_xiaomi.devices[1]["localip"] = "127.0.0.1"
  bridge, _, broker = make_bridge(
    setup=True, web_port=free_port(), xiaomi_credentials=tmp_path / "login.json",
    xiaomi_devices=tmp_path / "devices.json",
  )
  client = TestClient(TestServer(interface.create_app(bridge, broker, bridge.config), port=bridge.config.web_port))
  await client.start_server()
  yield SimpleNamespace(client=client, bridge=bridge, headers=origin(client.port))
  await client.close()


async def test_the_page_signs_in(setup_panel, fake_xiaomi):
  panel = setup_panel
  view = await (await panel.client.get("/api/state")).json()
  # No cooker yet: the page gets the sign-in and nothing to control.
  assert view["setup"] == {"phase": "idle", "cookers": [], "error": "", "code": 0}
  assert (view["state"], view["programs"], view["model"]) == (None, [], None)
  assert (await panel.client.get("/api/setup/code")).status == 404  # nothing on offer yet
  # A round starts, and its first code is on offer until the long poll answers.
  release = asyncio.Event()

  async def on_poll():
    await release.wait()

  fake_xiaomi.on_poll = on_poll
  round_ = asyncio.create_task(panel.bridge.setup.round())
  for _ in range(500):
    if panel.bridge.setup.code is not None:
      break
    await asyncio.sleep(0.01)
  response = await panel.client.get("/api/setup/code")
  assert (response.status, response.content_type, await response.read()) == (200, "image/png", PNG)
  assert response.headers["Cache-Control"] == "no-store"
  assert response.headers["Cross-Origin-Resource-Policy"] == "same-origin"
  view = await (await panel.client.get("/api/state")).json()
  assert (view["setup"]["phase"], view["setup"]["code"]) == ("waiting", 1)
  # Only the page itself asks for another round, and asks for nothing else.
  assert (await panel.client.post("/api/setup", json={})).status == 403
  foreign = {**panel.headers, "Origin": "http://evil.example"}
  assert (await panel.client.post("/api/setup", json={}, headers=foreign)).status == 403
  plain = {**panel.headers, "Content-Type": "text/plain"}
  assert (await panel.client.post("/api/setup", data="{}", headers=plain)).status == 415
  assert (await panel.client.post("/api/setup", json={"action": "start"}, headers=panel.headers)).status == 400
  # While the round runs the request changes nothing.
  response = await panel.client.post("/api/setup", json={}, headers=panel.headers)
  assert (response.status, (await response.json())["setup"]["phase"]) == (200, "waiting")
  # There is no cooker to command yet.
  response = await panel.client.post("/api/command", json={"action": "stop"}, headers=panel.headers)
  assert (response.status, await response.json()) == (503, {"status": "setup"})
  release.set()
  assert (await asyncio.wait_for(round_, 10))["did"] == "2"
  assert (await panel.client.get("/api/setup/code")).status == 404
  view = await (await panel.client.get("/api/state")).json()
  assert (view["setup"]["phase"], view["setup"]["cookers"][0]["name"]) == ("saved", "Рисоварка")
  response = await panel.client.post("/api/setup", json={}, headers=panel.headers)
  assert (await response.json())["setup"]["phase"] == "saved"


async def test_hold_recipes_from_the_page(panel):
  headers, url = panel.headers, "/api/command"
  band = panel.bridge.config.hold_band
  response = await panel.client.post(url, json={"action": "start", "profile": "aspic"}, headers=headers)
  body = await response.json()
  assert (response.status, body["status"]) == (200, "ok")
  assert panel.broker.to(panel.bridge.topics.result)[0]["program"] == "aspic"
  assert panel.cooker.calls[0] == ("hold", band(96), 360)
  response = await panel.client.post(
    url, json={"action": "start", "profile": "multicooker", "temperature": 85, "minutes": 30}, headers=headers)
  assert response.status == 200
  assert panel.broker.to(panel.bridge.topics.result)[-1]["temperature"] == 85
  assert [call for call in panel.cooker.calls if call[0] == "hold"] == [("hold", band(96), 360), ("hold", band(85), 30)]
  # What a recipe does not take is refused here, before the bridge.
  high = panel.bridge.config.water_targets[1]
  for command in (
    {"action": "start", "profile": "stewing", "temperature": 60},  # its temperature is the recipe's
    {"action": "start", "profile": "stewing", "delay": 5},  # a hold is not started later
    {"action": "start", "profile": "stewing", "auto_keep_warm": True},
    {"action": "start", "profile": "multicooker", "temperature": high + 1},
    {"action": "start", "profile": "multicooker", "minutes": 0},
    {"action": "start", "profile": "stewing", "minutes": True},
  ):
    response = await panel.client.post(url, json=command, headers=headers)
    assert (response.status, await response.json()) == (400, {"status": "invalid_command"}), command
  assert len(panel.cooker.calls) == 4


async def test_recipe_in_steps_from_the_page(panel):
  headers, url = panel.headers, "/api/command"
  response = await panel.client.post(url, json={"action": "start", "profile": "pilaf"}, headers=headers)
  assert (response.status, (await response.json())["status"]) == (200, "ok")
  assert panel.cooker.calls[0] == ("hold", panel.bridge.config.hold_band(96), 15)
  # It takes nothing but its name.
  for command in ({"action": "start", "profile": "pilaf", "minutes": 30},
                  {"action": "start", "profile": "pilaf", "temperature": 90},
                  {"action": "start", "profile": "pilaf", "delay": 5},
                  {"action": "start", "profile": "pilaf", "auto_keep_warm": True}):
    response = await panel.client.post(url, json=command, headers=headers)
    assert (response.status, await response.json()) == (400, {"status": "invalid_command"}), command
  assert len(panel.cooker.calls) == 2
