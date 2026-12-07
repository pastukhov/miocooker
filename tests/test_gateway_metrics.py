# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""The numbers of the gateway, read from its page's server over the stub cooker."""

import asyncio
import json
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer

from conftest import KEEP_WARM, RUNNING, SCHEDULED, TOKEN, WAITING, make_bridge
from miocooker import service
from miocooker import web as interface
from miocooker.config import Config, Topics
from miocooker.cooker import Cooker, CookerStatus
from miocooker.metrics import Gateway
from miocooker.mqtt import Broker, PublishError
from test_guarded_commands import GuardCooker, command
from test_metrics import read, sample
from test_web import free_port, origin, panel


def values(raw):
  return CookerStatus.from_values(raw)


async def until(condition):
  for _ in range(500):
    if condition():
      return
    await asyncio.sleep(0.01)
  raise AssertionError("the gateway never got there")


async def cancel(task):
  task.cancel()
  with pytest.raises(asyncio.CancelledError):
    await task


async def client_for(bridge, broker):
  client = TestClient(TestServer(interface.create_app(bridge, broker, bridge.config), port=bridge.config.web_port))
  await client.start_server()
  return client


class Clock:
  """The wall the bridge stamps its states with."""

  value = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)

  @classmethod
  def now(cls):
    return cls.value


async def test_the_numbers_are_served_next_to_the_page(panel):
  response = await panel.client.get("/metrics")
  assert (response.status, response.content_type) == (200, "text/plain")
  assert response.headers["Content-Type"] == "text/plain; version=0.0.4; charset=utf-8"
  assert response.headers["Cache-Control"] == "no-store"
  assert response.headers["X-Content-Type-Options"] == "nosniff"
  samples = read(await response.text())
  assert sample(samples, "miocooker_build_info", component="gateway") == 1.0
  assert sample(samples, "process_resident_memory_bytes") > 0
  # Nothing was asked of the cooker yet, so there is no line that would tell its state.
  assert all(metric not in {"miocooker_state", "miocooker_cooker_reachable"} for metric, _ in samples)
  # A reading counts the requests before it, never itself.
  assert all(metric != "miocooker_http_requests_total" for metric, _ in samples)
  samples = read(await (await panel.client.get("/metrics")).text())
  assert sample(samples, "miocooker_http_requests_total", method="GET", route="/metrics", status="200") == 1.0


async def test_what_the_polls_of_the_cooker_say(panel):
  polling = asyncio.create_task(panel.bridge._poll(panel.broker))
  await until(lambda: panel.bridge.state is not None)
  await cancel(polling)
  state = panel.bridge.state
  samples = read(await (await panel.client.get("/metrics")).text())
  assert sample(samples, "miocooker_polls_total", result="ok") == 1.0
  assert sample(samples, "miocooker_poll_duration_seconds_count") == 1.0
  # The stub keeps a dish warm.
  assert sample(samples, "miocooker_state") == 3.0
  assert sample(samples, "miocooker_keep_warm_minutes") == state["keep_warm_minutes"]
  assert sample(samples, "miocooker_program_info", program=state["program"]) == 1.0
  assert sample(samples, "miocooker_temperature_celsius") == state["temperature"]
  assert sample(samples, "miocooker_cooker_reachable") == 1.0
  assert abs(sample(samples, "miocooker_last_poll_timestamp_seconds") - time.time()) < 5
  assert sample(samples, "miocooker_info_requests_total", result="failed") == 1.0  # the stub knows no model
  assert sample(samples, "miocooker_mqtt_connected") == 1.0
  assert sample(samples, "miocooker_command_queue") == 0.0


async def test_a_cooker_that_stops_answering():
  bridge, cooker, broker = make_bridge(poll_interval=0.02, idle_poll_interval=0.02, web_port=free_port())
  client = await client_for(bridge, broker)
  cooker.fail = True
  polling = asyncio.create_task(bridge._poll(broker))
  await until(lambda: "offline" in broker.to(bridge.topics.reachable))
  await cancel(polling)
  samples = read(await (await client.get("/metrics")).text())
  assert sample(samples, "miocooker_polls_total", result="MiioError") >= 3
  assert sample(samples, "miocooker_cooker_reachable") == 0.0
  assert all(metric != "miocooker_state" for metric, _ in samples)
  await client.close()


async def test_commands_by_action_by_who_asked_and_by_what_came_of_it():
  bridge, cooker, broker = make_bridge(web_port=free_port())
  bridge.cooker = cooker = GuardCooker()
  client = await client_for(bridge, broker)
  response = await client.post(
    "/api/command", json={"action": "start", "profile": "kuaizhu"}, headers=origin(client.port))
  assert response.status == 200
  cooker.value = values(WAITING)
  assert (await bridge.run_command(broker, json.dumps(command()).encode()))["ok"]  # guarded, so Alice's
  await bridge.run_command(broker, b'{"action":"stop"}')
  await bridge.run_command(broker, b'{"action":"hold","temperature":60,"minutes":30}')
  await bridge.run_command(broker, b'{"action":"start","profile":"pilaf"}')
  cooker.fail = True
  await bridge.run_command(broker, b'{"action":"start","profile":"kuaizhu"}')
  cooker.fail = False
  await bridge.run_command(broker, b'{"action":"sing a song"}')
  text = await (await client.get("/metrics")).text()
  assert "sing" not in text
  samples = read(text)
  for action, result, source in (("start", "ok", "page"), ("start", "ok", "alice"), ("stop", "ok", "mqtt"),
                                 ("hold", "ok", "mqtt"), ("start", "ok", "mqtt"), ("start", "failed", "mqtt"),
                                 ("other", "failed", "mqtt")):
    assert sample(samples, "miocooker_commands_total", action=action, result=result, source=source) == 1.0
  for program, source in (("kuaizhu", "page"), ("jingzhu", "alice"), ("hold", "mqtt"), ("pilaf", "mqtt")):
    assert sample(samples, "miocooker_programs_started_total", program=program, source=source) == 1.0
  # The failed start is a command that started nothing.
  assert all(carried != frozenset({("program", "kuaizhu"), ("source", "mqtt")})
             for metric, carried in samples if metric == "miocooker_programs_started_total")
  assert sample(samples, "miocooker_recipe_steps_started_total", recipe="pilaf", step="1") == 1.0
  assert sample(samples, "miocooker_command_duration_seconds_count", action="start") == 4.0
  assert sample(samples, "miocooker_http_requests_total", method="POST", route="/api/command", status="200") == 1.0
  await client.close()


async def test_the_cooking_that_ends(panel, monkeypatch):
  bridge, cooker, broker = panel.bridge, panel.cooker, panel.broker
  monkeypatch.setattr(service, "datetime", Clock)

  async def shows(raw):
    cooker.value = values(raw)
    await bridge._publish_state(broker, await cooker.status())

  await shows(WAITING)  # 12:00
  Clock.value += timedelta(minutes=1)
  await shows(RUNNING)  # 12:01
  samples = read(await (await panel.client.get("/metrics")).text())
  assert sample(samples, "miocooker_state") == 2.0
  assert sample(samples, "miocooker_remaining_minutes") == values(RUNNING).remaining
  Clock.value += timedelta(minutes=9)
  await shows(KEEP_WARM)  # 12:10: the dish is ready and kept warm
  samples = read(await (await panel.client.get("/metrics")).text())
  program = values(RUNNING).program.id
  assert sample(samples, "miocooker_state") == 3.0
  assert sample(samples, "miocooker_cooking_seconds_total", program=program) == 540.0
  assert sample(samples, "miocooker_program_ends_total", outcome="completed", program=program) == 1.0
  Clock.value += timedelta(minutes=1)
  await shows(WAITING)  # 12:11
  Clock.value += timedelta(minutes=1)
  await shows(RUNNING)  # 12:12
  Clock.value += timedelta(minutes=5)
  await shows(WAITING)  # 12:17: stopped before the end
  samples = read(await (await panel.client.get("/metrics")).text())
  assert sample(samples, "miocooker_state") == 0.0
  assert sample(samples, "miocooker_cooking_seconds_total", program=program) == 840.0
  assert sample(samples, "miocooker_program_ends_total", outcome="cancelled", program=program) == 1.0
  Clock.value += timedelta(minutes=1)
  await shows(SCHEDULED)  # 12:18: a start is scheduled
  assert sample(read(await (await panel.client.get("/metrics")).text()), "miocooker_state") == 1.0


async def test_every_request_is_counted_by_the_route_the_code_names(panel):
  client = panel.client
  await client.get("/api/state")
  await client.get("/api/recipes")
  await client.get("/style.css")
  assert (await client.get("/nowhere/at/all?token=secret")).status == 404
  # A name in the Host header is what DNS rebinding is made of.
  assert (await client.get("/metrics", headers={"Host": "attacker.example"})).status == 403
  assert (await client.post("/api/command", json={"action": "stop"})).status == 403  # not from the page
  text = await (await client.get("/metrics")).text()
  assert "nowhere" not in text and "attacker" not in text and "secret" not in text
  samples = read(text)
  for method, route, status in (("GET", "/api/state", "200"), ("GET", "/api/recipes", "200"), ("GET", "/style.css", "200"),
                                ("GET", "other", "404"), ("GET", "/metrics", "403"), ("POST", "/api/command", "403")):
    assert sample(samples, "miocooker_http_requests_total", method=method, route=route, status=status) == 1.0
  assert sample(samples, "miocooker_http_request_duration_seconds_count", route="/api/state") == 1.0


async def test_a_gateway_without_a_cooker_still_shows_what_it_is():
  bridge, _, _ = make_bridge(setup=True, web_port=free_port())
  client = await client_for(bridge, None)
  samples = read(await (await client.get("/metrics")).text())
  assert sample(samples, "miocooker_build_info", component="gateway") == 1.0
  assert all(metric not in {"miocooker_state", "miocooker_mqtt_connected"} for metric, _ in samples)
  await client.close()


async def test_the_mqtt_connection_is_counted():
  measured = Gateway()
  broker = Broker(Config(None, None, None, None, "Мультиварка", "ru"), Topics("home/cooker/cooker"), metrics=measured)
  broker.loop = asyncio.get_running_loop()
  given = []

  def publish(topic, payload, qos, retain):
    given.append((topic, payload, qos, retain))
    return SimpleNamespace(rc=0, wait_for_publish=lambda timeout: None, is_published=lambda: True)

  # paho's client, replaced: no broker is near.
  broker.client = SimpleNamespace(is_connected=lambda: True, publish=publish)
  await broker.publish(broker.topics.state, {"mode": "waiting"}, retain=True)
  broker.client.is_connected = lambda: False
  with pytest.raises(PublishError):
    await broker.publish(broker.topics.state, {"mode": "waiting"}, retain=True)
  broker.commands = asyncio.Queue(maxsize=1)
  broker._enqueue(0.0, b"first")
  broker._enqueue(0.0, b"second")  # the queue is full
  broker._on_disconnect(None, None, None, SimpleNamespace(is_failure=True), None)
  await asyncio.sleep(0)
  samples = read(measured.registry.render())
  assert sample(samples, "miocooker_mqtt_publications_total", topic="state", result="ok") == 1.0
  assert sample(samples, "miocooker_mqtt_publications_total", topic="state", result="failed") == 1.0
  assert sample(samples, "miocooker_commands_dropped_total", reason="queue_full") == 1.0
  assert sample(samples, "miocooker_mqtt_disconnections_total") == 1.0
  assert len(given) == 1 and given[0][2:] == (1, True)


async def test_a_request_to_the_cooker_sent_again_is_counted(make_cooker):
  server = await make_cooker(silent=1, token=TOKEN)
  server.outcomes["get_prop"] = [KEEP_WARM]
  cooker = Cooker("127.0.0.1", TOKEN, port=server.port, timeout=0.2, retries=2)
  counted = []
  cooker.client.retried = lambda: counted.append(1)
  assert (await cooker.status()).mode == "autokeepwarm"  # the first ask was not answered; the second was
  assert counted == [1]
  cooker.close()


def test_the_bridge_counts_the_requests_its_cooker_sends_again():
  bridge, _, _ = make_bridge()
  assert bridge.cooker.client.retried == bridge.metrics.retries.add
