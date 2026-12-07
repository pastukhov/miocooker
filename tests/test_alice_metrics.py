# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""The numbers of the Alice adapter: on its own port, for whoever knows the token, and what they count."""

import base64
import time
from dataclasses import replace

from aiohttp.test_utils import TestClient, TestServer

from miocooker import metrics
from miocooker.alice.auth import REDIRECT_URI
from miocooker.alice.server import AUTH, METRICS, create_app
from test_alice_adapter import MODE, cap, device, rig
from test_alice_notifications import notifier_env
from test_alice_reverse_proxy import PASSWORD, form, proxied, tls_contexts
from test_alice_server import api
from test_metrics import read, sample

RANGE = "devices.capabilities.range"
TOKEN = "metrics-token-for-tests-0123456789"


async def act(api, *devices, number=1):
  """One command from Yandex, under a request id of its own; what came of its first device."""
  response = await api.post("/v1.0/user/devices/action", headers={"X-Request-Id": f"metrics-{number}"},
                            json={"payload": {"devices": list(devices)}})
  assert response.status == 200
  return (await response.json())["payload"]["devices"][0]["capabilities"][0]["state"]["action_result"]


def numbers(api) -> dict:
  return read(api.app[METRICS].read())


async def test_the_numbers_are_on_the_adapters_own_port_for_whoever_knows_the_token(api, rig):
  # Without a token configured there is no route at all, whatever is sent.
  assert (await api.get("/metrics", headers={"Authorization": "Bearer " + TOKEN})).status == 404
  async with TestClient(TestServer(create_app(replace(rig.config, metrics_token=TOKEN), background=False))) as collector:
    # Whoever reaches the port a reverse proxy publishes sees what a request without a route sees.
    for headers in ({}, {"Authorization": "Bearer " + TOKEN[:-1] + "0"}, {"Authorization": "Bearer short"},
                    {"Authorization": "Basic " + TOKEN}, {"Authorization": TOKEN}):
      response = await collector.get("/metrics", headers=headers)
      assert (response.status, response.content_type) == (404, "text/plain")
    response = await collector.get("/metrics", headers={"Authorization": "bearer " + TOKEN})
    assert (response.status, response.content_type) == (200, "text/plain")
    assert response.headers["Content-Type"] == "text/plain; version=0.0.4; charset=utf-8"
    assert response.headers["Cache-Control"] == "no-store"
    text = await response.text()
    # The other routes of the port are not opened by the token.
    assert (await collector.get("/v1.0/user/devices", headers={"Authorization": "Bearer " + TOKEN})).status == 401
  assert TOKEN not in text
  samples = read(text)
  assert sample(samples, "miocooker_build_info", component="alice") == 1.0
  assert sample(samples, "miocooker_alice_allow_start") == 1.0
  assert sample(samples, "miocooker_alice_uncertain_command") == 0.0
  assert sample(samples, "miocooker_alice_journal_rows") == 0.0
  assert sample(samples, "miocooker_alice_http_requests_total", method="GET", route="/metrics", status="404") == 5.0


async def test_what_yandex_asks_and_what_came_of_it(api, rig):
  assert (await api.get("/v1.0/user/devices")).status == 200
  await api.post("/v1.0/user/devices/query", json={"devices": [{"id": rig.config.device_id}]})
  assert await act(api, device(cap(value=False)), number=1) == {"status": "DONE"}
  # Switching on asks for a programme chosen first.
  assert (await act(api, device(cap(value=True)), number=2))["error_code"] == "HUMAN_INVOLVEMENT_NEEDED"
  assert (await act(api, device(cap(MODE, "cereals")), number=3))["status"] == "DONE"
  assert (await act(api, device(cap(value=True)), number=4))["status"] == "DONE"
  # Two devices of the cooker in one scene have no guaranteed order, and so are refused.
  scene = await act(api, device(cap(MODE, "baking"), cap(RANGE, 70)),
                    device(cap(value=False), id=rig.config.device_id + "-duration"), number=5)
  assert scene["error_code"] == "INVALID_ACTION"
  assert (await act(api, {"id": "no-such-device", "capabilities": [cap(value=False)]}, number=6))["error_code"] == "DEVICE_NOT_FOUND"
  assert (await api.get("/v1.0/user/devices", headers={"Authorization": "Bearer not-a-token"})).status == 401
  samples = numbers(api)
  assert sample(samples, "miocooker_alice_discoveries_total") == 1.0  # the refused call never reached the handler
  assert sample(samples, "miocooker_alice_device_online") == 1.0
  assert sample(samples, "miocooker_alice_queries_total", result="online") == 1.0
  for kind, result in (("off", "done"), ("on", "HUMAN_INVOLVEMENT_NEEDED"), ("program", "done"), ("on", "done"),
                       ("program+temperature", "INVALID_ACTION"), ("duration", "INVALID_ACTION"), ("off", "DEVICE_NOT_FOUND")):
    assert sample(samples, "miocooker_alice_actions_total", action=kind, result=result) == 1.0
  assert sample(samples, "miocooker_alice_journal_rows") == 6.0  # one for each command Yandex sent
  assert sample(samples, "miocooker_alice_gateway_requests_total", path="/api/command", result="ok") == 2.0
  assert sample(samples, "miocooker_alice_gateway_requests_total", path="/api/state", result="ok") >= 6
  assert abs(sample(samples, "miocooker_alice_gateway_last_success_timestamp_seconds") - time.time()) < 5
  assert sample(samples, "miocooker_alice_gateway_request_duration_seconds_count", path="/api/command") == 2.0
  for method, route, status in (("GET", "/v1.0/user/devices", "200"), ("GET", "/v1.0/user/devices", "401"),
                                ("POST", "/v1.0/user/devices/query", "200"), ("POST", "/v1.0/user/devices/action", "200")):
    assert sample(samples, "miocooker_alice_http_requests_total", method=method, route=route, status=status) >= 1
  assert sample(samples, "miocooker_alice_http_request_duration_seconds_count", route="/v1.0/user/devices/action") == 6.0
  # Nothing Yandex sent is a label: neither an id, nor a token, nor a request id.
  assert all("no-such-device" not in carried and "not-a-token" not in carried for _, carried in samples)
  assert "metrics-1" not in api.app[METRICS].read()


async def test_a_gateway_that_does_not_answer(api, rig):
  await api.get("/v1.0/user/devices")
  rig.fake.get_status = 500
  await api.post("/v1.0/user/devices/query", json={"devices": [{"id": rig.config.device_id}]})
  # Back again, but refusing a command: the cooker is busy elsewhere.
  rig.fake.get_status = 200
  rig.fake.command_status, rig.fake.command_body = 502, {"status": "failed", "error": "busy", "error_code": "DEVICE_BUSY"}
  assert (await act(api, device(cap(value=False)), number=1))["error_code"] == "DEVICE_BUSY"
  samples = numbers(api)
  assert sample(samples, "miocooker_alice_queries_total", result="DEVICE_UNREACHABLE") == 1.0
  assert sample(samples, "miocooker_alice_device_online") == 1.0  # the cooker answered again before the command
  assert sample(samples, "miocooker_alice_gateway_requests_total", path="/api/state", result="DEVICE_UNREACHABLE") == 1.0
  assert sample(samples, "miocooker_alice_gateway_requests_total", path="/api/command", result="DEVICE_BUSY") == 1.0
  assert sample(samples, "miocooker_alice_actions_total", action="off", result="DEVICE_BUSY") == 1.0


async def test_tokens_are_counted(api, rig):
  store, config = api.app[AUTH], rig.config

  async def token(data, secret=config.client_secret):
    # Yandex names the client in the Authorization header, and nowhere else; the
    # fixture's own bearer token is for /v1.0.
    named = base64.b64encode(f"{config.client_id}:{secret}".encode()).decode("ascii")
    response = await api.post("/oauth/token", data=data, headers={"Authorization": "Basic " + named})
    assert response.status in (200, 400, 401)
    return response

  code = store.issue_code({"client_id": config.client_id, "redirect_uri": REDIRECT_URI, "challenge": None})
  response = await token({"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT_URI})
  tokens = await response.json()
  assert response.status == 200 and tokens["refresh_token"]
  response = await token({"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"]})
  assert response.status == 200
  refused = (
    ({"grant_type": "refresh_token", "refresh_token": "made-up"}, config.client_secret),
    ({"grant_type": "authorization_code", "code": "made-up", "redirect_uri": REDIRECT_URI}, config.client_secret),
    ({"grant_type": "password", "username": "owner", "password": "hunter2"}, config.client_secret),
    ({"grant_type": "authorization_code", "code": "made-up", "redirect_uri": REDIRECT_URI}, "wrong"),
  )
  for data, secret in refused:
    assert (await token(data, secret)).status in (400, 401)
  samples = numbers(api)
  for grant, result, count in (("authorization_code", "issued", 2), ("refresh_token", "issued", 1),
                               ("refresh_token", "invalid_grant", 1), ("authorization_code", "invalid_grant", 1),
                               ("other", "unsupported_grant_type", 1), ("authorization_code", "invalid_client", 1)):
    assert sample(samples, "miocooker_alice_oauth_tokens_total", grant=grant, result=result) == count
  assert "hunter2" not in api.app[METRICS].read()


async def test_sign_ins_are_counted(proxied):
  measured = proxied.backend.app[METRICS]
  nonce = await form(proxied)
  response = await proxied.client.post("/oauth/authorize", data={"nonce": nonce, "username": "owner", "password": "wrong"},
                                       headers={"Origin": proxied.config.public_url}, allow_redirects=False)
  assert response.status == 401
  assert sample(read(measured.read()), "miocooker_alice_logins_total", result="wrong_credentials") == 1.0
  nonce = await form(proxied)
  response = await proxied.client.post("/oauth/authorize", data={"nonce": nonce, "username": "owner", "password": PASSWORD},
                                       headers={"Origin": proxied.config.public_url}, allow_redirects=False)
  assert response.status == 302
  samples = read(measured.read())
  assert sample(samples, "miocooker_alice_logins_total", result="accepted") == 1.0
  assert sample(samples, "miocooker_alice_http_requests_total", method="POST", route="/oauth/authorize", status="302") == 1.0
  assert sample(samples, "miocooker_alice_http_requests_total", method="POST", route="/oauth/authorize", status="401") == 1.0


async def test_reports_to_yandex_are_counted(notifier_env):
  env = notifier_env
  env.notifier.metrics = measured = metrics.Alice()
  await env.notifier.tick()
  env.now += 1
  env.state = {"id": "cooker-1", "status": "offline"}
  env.replies.append((429, {"Retry-After": "1"}, {}))
  await env.notifier.tick()
  assert env.notifier.backlog == (1, False)
  env.replies.append((400, {}, {}))
  env.monotonic = 100.0  # the time to try again
  await env.notifier.tick()
  assert env.notifier.backlog == (0, True)
  await env.notifier.tick()  # nothing more is sent until the account is linked again
  samples = read(measured.registry.render())
  assert sample(samples, "miocooker_alice_notifications_total", kind="state", result="accepted") == 1.0
  assert sample(samples, "miocooker_alice_notifications_total", kind="state", result="deferred") == 1.0
  assert sample(samples, "miocooker_alice_notifications_total", kind="state", result="suspended") == 1.0


async def test_a_programme_chosen_by_voice_and_a_start_not_confirmed_are_shown(api, rig):
  assert (await act(api, device(cap(MODE, "cereals")), number=1))["status"] == "DONE"
  samples = numbers(api)
  assert sample(samples, "miocooker_alice_selected_program_info", program="cereals") == 1.0
  assert sample(samples, "miocooker_alice_uncertain_command") == 0.0
  rig.fake.command_delay = 3  # longer than the adapter waits for the gateway
  assert (await act(api, device(cap(value=True)), number=2))["error_code"] == "DEVICE_UNREACHABLE"
  samples = numbers(api)
  assert all(metric != "miocooker_alice_selected_program_info" for metric, _ in samples)
  assert sample(samples, "miocooker_alice_uncertain_command") == 1.0
  # While it stands, a start is refused without asking the gateway.
  assert (await act(api, device(cap(value=True)), number=3))["error_code"] == "HUMAN_INVOLVEMENT_NEEDED"
  # ...and no command reached the gateway for it.
  assert all(carried != frozenset({("path", "/api/command"), ("result", "ok")})
             for metric, carried in numbers(api).items() if metric == "miocooker_alice_gateway_requests_total")
  rig.fake.command_delay = 0
  assert (await act(api, device(cap(value=False)), number=4))["status"] == "DONE"  # a stop clears it
  assert sample(numbers(api), "miocooker_alice_uncertain_command") == 0.0
