# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""Exercise notifications against a local HTTP stand-in for Yandex."""

import asyncio
import copy
from collections import deque
from datetime import datetime, timezone
from email.utils import format_datetime
from types import SimpleNamespace

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer


@pytest.fixture
async def notifier_env(monkeypatch):
  from miocooker.alice import notifications

  env = SimpleNamespace(
    linked=True, generation=1, now=1_800_000_000.0, monotonic=0.0,
    requests=[], replies=deque(), snapshot_calls=0, disconnect=False, callback_hook=None,
    discovery={
      "id": "cooker-1", "name": "Мультиварка",
      "type": "devices.types.cooking.multicooker",
      "status_info": {"reportable": True},
      "capabilities": [{"type": "devices.capabilities.on_off", "retrievable": True,
                        "reportable": True}],
    },
    state={"id": "cooker-1", "status": "online", "capabilities": [
      {"type": "devices.capabilities.on_off", "state": {"instance": "on", "value": False}},
    ]},
  )
  monkeypatch.setattr(notifications, "time", lambda: env.now)
  monkeypatch.setattr(notifications, "monotonic", lambda: env.monotonic)
  monkeypatch.setattr(notifications, "uniform", lambda low, high: low)

  async def callback(request):
    env.requests.append({"path": request.path, "body": await request.json(),
                         "authorization": request.headers.get("Authorization")})
    if env.callback_hook:
      env.callback_hook()
    if env.disconnect:
      env.disconnect = False
      request.transport.close()
      return web.Response()
    status, headers, body = env.replies.popleft() if env.replies else (
      202, {}, {"status": "ok", "request_id": "callback-request-1"})
    return web.json_response(body, status=status, headers=headers)

  app = web.Application()
  app.router.add_post("/api/v1/skills/skill-1/callback/{kind}", callback)
  server = TestServer(app)
  await server.start_server()

  async def get_snapshot():
    env.snapshot_calls += 1
    return copy.deepcopy(env.discovery), copy.deepcopy(env.state)

  async with aiohttp.ClientSession() as session:
    env.session, env.server, env.get_snapshot = session, server, get_snapshot
    env.notifier = notifications.Notifier(
      session, skill_id="skill-1", token="owner-secret", user_id="owner-1",
      get_snapshot=get_snapshot, is_linked=lambda: env.linked,
      generation=lambda: env.generation, base_url=str(server.make_url("")),
    )
    yield env
  await server.close()


async def test_initial_state_uses_oauth_and_is_not_repeated(notifier_env):
  env = notifier_env
  await env.notifier.tick()
  await env.notifier.tick()
  assert env.requests == [{
    "path": "/api/v1/skills/skill-1/callback/state",
    "authorization": "OAuth owner-secret",
    "body": {"ts": 1_800_000_000.0, "payload": {
      "user_id": "owner-1", "devices": [{"id": "cooker-1", "status": "online", "capabilities": [
        {"type": "devices.capabilities.on_off", "state": {"instance": "on", "value": False}},
      ]}],
    }},
  }]


async def test_offline_then_online_and_local_state_changes_are_reported(notifier_env):
  env = notifier_env
  await env.notifier.tick()
  env.now += 1
  env.state = {"id": "cooker-1", "status": "offline"}
  await env.notifier.tick()
  env.now += 1
  env.state = {"id": "cooker-1", "status": "online", "capabilities": [
    {"type": "devices.capabilities.on_off", "state": {"instance": "on", "value": True}},
  ]}
  await env.notifier.tick()
  assert [request["body"]["payload"]["devices"][0] for request in env.requests] == [
    {"id": "cooker-1", "status": "online", "capabilities": [
      {"type": "devices.capabilities.on_off", "state": {"instance": "on", "value": False}}]},
    {"id": "cooker-1", "status": "offline"},
    {"id": "cooker-1", "status": "online", "capabilities": [
      {"type": "devices.capabilities.on_off", "state": {"instance": "on", "value": True}}]},
  ]


async def test_changed_discovery_notifies_user_id_without_devices(notifier_env):
  env = notifier_env
  await env.notifier.tick()
  env.now += 1
  env.discovery["capabilities"].append({
    "type": "devices.capabilities.mode", "retrievable": True, "reportable": True,
    "parameters": {"instance": "program", "modes": [{"value": "baking"}]},
  })
  await env.notifier.tick()
  await env.notifier.tick()
  assert len(env.requests) == 2
  assert env.requests[1] == {
    "path": "/api/v1/skills/skill-1/callback/discovery",
    "authorization": "OAuth owner-secret",
    "body": {"ts": 1_800_000_001.0, "payload": {"user_id": "owner-1"}},
  }


async def test_temporary_failure_retries_original_event_without_busy_loop(notifier_env):
  env = notifier_env
  env.replies.append((503, {}, {"status": "error"}))
  await env.notifier.tick()
  first = copy.deepcopy(env.requests[0])
  env.now += 10
  env.monotonic = .5
  await env.notifier.tick()
  assert len(env.requests) == 1
  env.monotonic = 1.1
  await env.notifier.tick()
  await env.notifier.tick()
  assert env.requests == [first, first]


@pytest.mark.parametrize("retry_after", ["30", "date"])
async def test_rate_limit_respects_retry_after_before_sending_latest_state(notifier_env, retry_after):
  env = notifier_env
  if retry_after == "date":
    retry_after = format_datetime(datetime.fromtimestamp(env.now + 30, timezone.utc), usegmt=True)
  env.replies.append((429, {"Retry-After": retry_after}, {}))
  await env.notifier.tick()
  env.now += 3
  env.monotonic = 3
  env.state["capabilities"][0]["state"]["value"] = True
  await env.notifier.tick()
  env.monotonic = 29.9
  await env.notifier.tick()
  assert len(env.requests) == 1
  env.monotonic = 30
  await env.notifier.tick()
  assert len(env.requests) == 2
  assert env.requests[-1]["body"]["ts"] == 1_800_000_003.0
  assert env.requests[-1]["body"]["payload"]["devices"][0]["capabilities"][0]["state"]["value"] is True


@pytest.mark.parametrize("status", [200, 400, 401, 403, 404, 307])
async def test_nonretryable_response_suspends_until_relink(notifier_env, status, caplog):
  env = notifier_env
  env.replies.append((status, {"Location": "/api/v1/skills/skill-1/callback/stolen"},
                      {"error_code": "UNKNOWN_USER", "error_message": "owner-secret"}))
  await env.notifier.tick()
  env.now += 1000
  env.monotonic = 1000
  env.state["capabilities"][0]["state"]["value"] = True
  await env.notifier.tick()
  await env.notifier.tick()
  assert len(env.requests) == 1
  assert "owner-secret" not in caplog.text
  env.generation += 1
  await env.notifier.tick()
  assert len(env.requests) == 2
  assert env.requests[-1]["body"]["ts"] == 1_800_001_000.0


async def test_unlinked_account_is_not_polled_and_pending_retry_is_discarded(notifier_env):
  env = notifier_env
  env.linked = False
  await env.notifier.tick()
  assert env.snapshot_calls == 0
  assert not env.requests
  env.linked = True
  env.replies.append((503, {}, {}))
  await env.notifier.tick()
  env.linked = False
  env.generation += 1
  env.monotonic = 2
  await env.notifier.tick()
  assert len(env.requests) == 1
  env.linked = True
  env.generation += 1
  env.now += 100
  await env.notifier.tick()
  assert len(env.requests) == 2
  assert env.requests[-1]["body"]["ts"] == 1_800_000_100.0


async def test_unlink_during_snapshot_prevents_callback(notifier_env):
  env = notifier_env

  async def unlink_while_reading():
    result = await env.get_snapshot()
    env.linked = False
    env.generation += 1
    return result

  env.notifier.get_snapshot = unlink_while_reading
  await env.notifier.tick()
  assert not env.requests


async def test_network_failure_can_retry_without_losing_change(notifier_env):
  env = notifier_env
  env.disconnect = True
  await env.notifier.tick()
  env.monotonic = 1.1
  env.now += 1
  await env.notifier.tick()
  assert len(env.requests) == 2
  assert env.requests[0] == env.requests[1]


async def test_pending_events_coalesce_and_discovery_precedes_new_state(notifier_env):
  env = notifier_env
  env.replies.append((503, {}, {}))
  await env.notifier.tick()
  env.discovery["capabilities"].append({
    "type": "devices.capabilities.mode", "retrievable": True, "reportable": True,
    "parameters": {"instance": "program", "modes": [{"value": "baking"}]},
  })
  for index, value in enumerate([True, False, True]):
    env.now += .1
    env.monotonic = (index + 1) / 10
    env.state["capabilities"][0]["state"]["value"] = value
    await env.notifier.tick()
  assert len(env.requests) == 1
  env.monotonic = 1.1
  await env.notifier.tick()
  await env.notifier.tick()
  assert [request["path"].rsplit("/", 1)[-1] for request in env.requests] == [
    "state", "discovery", "state",
  ]
  assert env.requests[-1]["body"]["payload"]["devices"][0]["capabilities"][0]["state"]["value"] is True
  assert env.requests[-1]["body"]["ts"] > env.requests[0]["body"]["ts"]


async def test_unknown_values_and_capability_order_do_not_create_changes(notifier_env):
  env = notifier_env
  env.state["capabilities"].append({"type": "devices.capabilities.mode", "state": {
    "instance": "program", "value": "baking",
  }})
  await env.notifier.tick()
  env.state["capabilities"].reverse()
  await env.notifier.tick()
  env.state["capabilities"][0]["state"]["value"] = None
  await env.notifier.tick()
  assert len(env.requests) == 1
  env.state["capabilities"][1]["state"]["value"] = True
  await env.notifier.tick()
  assert len(env.requests) == 2
  assert env.requests[-1]["body"]["payload"]["devices"][0]["capabilities"] == [
    {"type": "devices.capabilities.on_off", "state": {"instance": "on", "value": True}},
  ]


async def test_offline_callback_never_contains_stale_capability_values(notifier_env):
  env = notifier_env
  env.state["status"] = "offline"
  await env.notifier.tick()
  assert env.requests[0]["body"]["payload"]["devices"] == [{"id": "cooker-1", "status": "offline"}]


async def test_timestamps_do_not_go_backwards_when_system_clock_moves(notifier_env):
  env = notifier_env
  await env.notifier.tick()
  env.now -= 10
  env.state["capabilities"][0]["state"]["value"] = True
  await env.notifier.tick()
  assert env.requests[1]["body"]["ts"] >= env.requests[0]["body"]["ts"]


async def test_snapshot_failure_is_sanitized_and_worker_can_recover(notifier_env, caplog):
  env = notifier_env

  async def failed_snapshot():
    raise ValueError("owner-secret from gateway")

  env.notifier.get_snapshot = failed_snapshot
  await env.notifier.tick()
  assert not env.requests
  assert "owner-secret" not in caplog.text
  env.notifier.get_snapshot = env.get_snapshot
  await env.notifier.tick()
  assert len(env.requests) == 1


@pytest.mark.parametrize("base_url", [
  "https://example.com", "http://dialogs.yandex.net", "https://dialogs.yandex.net.evil.example",
  "https://owner-secret@dialogs.yandex.net", "https://dialogs.yandex.net/other",
  "https://dialogs.yandex.net?token=leak", "http://192.168.203.1",
])
async def test_owner_token_cannot_be_sent_to_configured_remote_host(notifier_env, base_url):
  from miocooker.alice.notifications import Notifier

  env = notifier_env
  with pytest.raises(ValueError):
    Notifier(env.session, skill_id="skill-1", token="owner-secret", user_id="owner-1",
             get_snapshot=env.get_snapshot, is_linked=lambda: True, generation=lambda: 1,
             base_url=base_url)
  assert not env.requests


async def test_run_propagates_cancellation_without_extra_callbacks(notifier_env):
  env = notifier_env
  task = asyncio.create_task(env.notifier.run())
  try:
    async with asyncio.timeout(1):
      while not env.requests:
        await asyncio.sleep(.001)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
      await task
    assert len(env.requests) == 1
  finally:
    task.cancel()


async def test_unknown_property_does_not_forget_known_value_when_capability_changes(notifier_env):
  env = notifier_env
  env.state["properties"] = [{"type": "devices.properties.float", "state": {
    "instance": "temperature", "value": 60,
  }}]
  await env.notifier.tick()
  env.state["capabilities"][0]["state"]["value"] = True
  env.state["properties"][0]["state"]["value"] = None
  await env.notifier.tick()
  env.state["properties"][0]["state"]["value"] = 60
  await env.notifier.tick()
  assert len(env.requests) == 2


async def test_unlink_during_discovery_does_not_send_pending_state(notifier_env):
  env = notifier_env
  await env.notifier.tick()
  env.discovery["name"] = "Кухонная мультиварка"
  env.state["capabilities"][0]["state"]["value"] = True

  def unlink():
    env.linked = False
    env.generation += 1

  env.callback_hook = unlink
  await env.notifier.tick()
  assert [request["path"].rsplit("/", 1)[-1] for request in env.requests] == ["state", "discovery"]


async def test_backoff_grows_but_does_not_exceed_one_minute(notifier_env):
  env = notifier_env
  env.replies.extend((503, {}, {}) for _ in range(10))
  await env.notifier.tick()
  for deadline in [1, 3, 7, 15, 31, 63, 123, 183, 243]:
    count = len(env.requests)
    env.monotonic = deadline - .01
    await env.notifier.tick()
    assert len(env.requests) == count
    env.monotonic = deadline
    await env.notifier.tick()
    assert len(env.requests) == count + 1
  assert len({request["body"]["ts"] for request in env.requests}) == 1


@pytest.mark.parametrize("override", [
  {"skill_id": "../other"}, {"skill_id": ""}, {"token": ""}, {"token": "token\r\nX-Leak: true"},
  {"user_id": ""}, {"interval": 0}, {"interval": -1}, {"interval": float("nan")},
])
async def test_invalid_identifiers_secrets_or_poll_interval_are_rejected(notifier_env, override):
  from miocooker.alice.notifications import Notifier

  env = notifier_env
  params = {"skill_id": "skill-1", "token": "owner-secret", "user_id": "owner-1", "interval": 2.}
  params.update(override)
  with pytest.raises(ValueError):
    Notifier(env.session, **params, get_snapshot=env.get_snapshot, is_linked=lambda: True,
             generation=lambda: 1, base_url=str(env.server.make_url("")))
  assert not env.requests


async def test_error_response_cannot_echo_token_into_logs(notifier_env, caplog):
  env = notifier_env
  env.replies.append((400, {}, {"request_id": "owner-secret", "error_message": "owner-secret"}))
  await env.notifier.tick()
  assert "owner-secret" not in caplog.text
