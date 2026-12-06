# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
import asyncio
import json
import logging
import time
from datetime import datetime, timezone

import pytest
from aiohttp.test_utils import TestClient, TestServer

from miocooker.alice.auth import REDIRECT_URI
from miocooker.alice import server
from miocooker.alice.server import ADAPTER, AUTH, create_app
from test_alice_adapter import MODE, cap, device, rig


@pytest.fixture
async def api(rig):
  async with TestClient(TestServer(create_app(rig.config, background=False))) as client:
    store = client.app[AUTH]
    code = store.issue_code({'client_id': rig.config.client_id, 'redirect_uri': REDIRECT_URI, 'challenge': None})
    response = await client.post('/oauth/token', data={
      'grant_type': 'authorization_code', 'code': code, 'client_id': rig.config.client_id,
      'client_secret': rig.config.client_secret, 'redirect_uri': REDIRECT_URI,
    })
    assert response.status == 200
    tokens = await response.json()
    client.session.headers.update({'Authorization': 'Bearer ' + tokens['access_token'], 'X-Request-Id': 'request-1'})
    yield client


async def test_health_is_unauthenticated_and_both_slash_forms_work(api):
  for path in ('/v1.0', '/v1.0/'):
    response = await api.head(path, headers={'Authorization': ''})
    assert response.status == 200 and await response.read() == b''


async def test_discovery_query_action_envelopes_and_unlink(api, rig):
  response = await api.get('/v1.0/user/devices')
  body = await response.json()
  assert body['request_id'] == 'request-1' and body['payload']['user_id'] == rig.config.user_id
  assert body['payload']['devices'][0]['type'] == 'devices.types.cooking.multicooker'
  assert response.headers['Cache-Control'] == 'no-store'
  response = await api.post('/v1.0/user/devices/query', json={'devices': [{'id': rig.config.device_id}]})
  assert response.status == 200
  queried = (await response.json())['payload']['devices'][0]
  assert queried == {'id': rig.config.device_id, 'capabilities': [cap(value=False)], 'properties': []}
  response = await api.post('/v1.0/user/devices/action', json={'payload': {'devices': [device(cap(value=False))]}})
  body = await response.json()
  assert body['request_id'] == 'request-1'
  assert body['payload']['devices'][0]['capabilities'][0]['state']['action_result'] == {'status': 'DONE'}
  response = await api.post('/v1.0/user/unlink')
  assert response.status == 200 and await response.json() == {'request_id': 'request-1'}
  assert (await api.get('/v1.0/user/devices')).status == 401


async def test_authorization_and_request_id_are_required(api, rig):
  for value in ('', 'Basic no', 'Bearer invalid', 'Bearer a b'):
    assert (await api.get('/v1.0/user/devices', headers={'Authorization': value})).status == 401
  for value in ('', 'x' * 129):
    assert (await api.get('/v1.0/user/devices', headers={'X-Request-Id': value})).status == 400
  assert not rig.fake.calls


@pytest.mark.parametrize('path,body', [
  ('query', {'payload': {'devices': [{'id': 'miocooker-01'}]}}),
  ('query', {'devices': 'bad'}),
  ('query', {'devices': [{'id': 42}]}),
  ('query', {'devices': [{'id': 'x'}, {'id': 'x'}]}),
  ('action', {'devices': [device(cap())]}),
  ('action', {'payload': {'devices': [device({'type': 'devices.capabilities.on_off', 'state': {}})]}}),
  ('action', {'payload': {'devices': [device(cap()), {'id': 'second', 'capabilities': []}]}}),
])
async def test_invalid_requests_are_rejected_before_any_command(api, rig, path, body):
  assert (await api.post('/v1.0/user/devices/' + path, json=body)).status == 400
  assert not rig.fake.calls


async def test_invalid_json_and_wrong_content_type_are_rejected(api, rig):
  for text in ('{"devices":[],"devices":[]}', '{"devices":[NaN]}', 'bad', '[' * 1200):
    response = await api.post('/v1.0/user/devices/query', data=text, headers={'Content-Type': 'application/json'})
    assert response.status == 400
  assert (await api.post('/v1.0/user/devices/action', data='{}')).status == 415
  response = await api.post('/v1.0/user/devices/query', data=' ' * 40000, headers={'Content-Type': 'application/json'})
  assert response.status == 413
  assert not rig.fake.calls


async def test_unavailable_device_is_http_200_with_protocol_error(api, rig):
  rig.fake.view['reachable'] = False
  response = await api.post('/v1.0/user/devices/query', json={'devices': [{'id': rig.config.device_id}]})
  assert response.status == 200
  assert (await response.json())['payload']['devices'][0]['error_code'] == 'DEVICE_UNREACHABLE'


async def test_no_local_gateway_routes_are_public(api):
  for path in ('/api/state', '/api/command', '/api/setup', '/config.toml', '/'):
    assert (await api.get(path)).status == 404


async def test_a_request_without_a_route_is_named_in_the_log(api, caplog):
  """A token URL typed wrong in the console ends as a request without a route.
  The log names it; ordinary GETs to unknown paths stay out of the log."""
  headers = {'User-Agent': 'Yandex\u200b/1.0'}
  with caplog.at_level(logging.WARNING, logger='miocooker.alice.server'):
    assert (await api.post('/oauth/token/', data={'grant_type': 'authorization_code'}, headers=headers)).status == 404
    assert (await api.get('/oauth/token', headers=headers)).status == 405
    assert (await api.post('/v1.0/tokens', json={}, headers={'User-Agent': 'curl/8.5.0'})).status == 404
    assert (await api.get('/nothing-here')).status == 404
  assert [record.getMessage() for record in caplog.records] == [
    'No route: POST /oauth/token/ answered 404 (User-Agent: Yandex?/1.0)',
    'No route: GET /oauth/token answered 405 (User-Agent: Yandex?/1.0)',
    'No route: POST /v1.0/tokens answered 404 (User-Agent: curl/8.5.0)',
  ]


async def test_unlink_revokes_action_authenticated_before_its_body_arrives(api, rig, monkeypatch):
  """The bearer check has run, but account linking is removed before the action."""
  entered, remaining = asyncio.Event(), asyncio.Event()
  original_json = server._json

  async def observed_json(request):
    if request.path.endswith('/action'):
      entered.set()  # The real authorization middleware has already accepted the headers.
    return await original_json(request)

  monkeypatch.setattr(server, '_json', observed_json)
  body = json.dumps({'payload': {'devices': [device(cap(MODE, 'cereals'), cap())]}}).encode()

  async def chunks():
    yield body[:12]
    await remaining.wait()
    yield body[12:]

  pending = asyncio.create_task(api.post(
    '/v1.0/user/devices/action', data=chunks(),
    headers={'Content-Type': 'application/json', 'X-Request-Id': 'slow-body'},
  ))
  try:
    await asyncio.wait_for(entered.wait(), 1)
    unlinked = await api.post('/v1.0/user/unlink', headers={'X-Request-Id': 'unlink-during-body'})
    assert unlinked.status == 200
    remaining.set()
    response = await asyncio.wait_for(pending, 1)
    assert response.status == 401, (await response.text(), rig.fake.calls)
    assert not rig.fake.calls
  finally:
    remaining.set()
    if not pending.done():
      pending.cancel()
    await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.parametrize('invalidate', ['unlink', 'expire'])
async def test_waiting_action_rechecks_token_after_acquiring_lock(api, rig, monkeypatch, invalidate):
  entered = asyncio.Event()
  original_json = server._json

  async def observed_json(request):
    value = await original_json(request)
    entered.set()
    return value

  monkeypatch.setattr(server, '_json', observed_json)
  adapter = api.app[ADAPTER]
  await adapter.lock.acquire()
  pending = asyncio.create_task(api.post('/v1.0/user/devices/action', json={
    'payload': {'devices': [device(cap(MODE, 'cereals'), cap())]},
  }, headers={'X-Request-Id': 'waiting-' + invalidate}))
  try:
    await asyncio.wait_for(entered.wait(), 1)
    if invalidate == 'unlink':
      api.app[AUTH].revoke_all()
    else:
      later = time.time() + 3601
      monkeypatch.setattr(time, 'time', lambda: later)
      # The cooker remains available: only authorization has expired.
      rig.fake.view['state']['updated_at'] = datetime.fromtimestamp(later, timezone.utc).isoformat()
    adapter.lock.release()
    response = await asyncio.wait_for(pending, 1)
    assert response.status == 401, (await response.text(), rig.fake.calls)
    assert not rig.fake.calls
  finally:
    if adapter.lock.locked():
      adapter.lock.release()
    if not pending.done():
      pending.cancel()
    await asyncio.gather(pending, return_exceptions=True)


async def test_action_rechecks_token_after_waiting_for_bridge_state(api, rig, monkeypatch):
  fetched, remaining = asyncio.Event(), asyncio.Event()
  bridge = api.app[ADAPTER].bridge
  original_state = bridge.state

  async def delayed_state():
    value = await original_state()  # Keep the actual local HTTP exchange.
    fetched.set()
    await remaining.wait()
    return value

  monkeypatch.setattr(bridge, 'state', delayed_state)
  pending = asyncio.create_task(api.post('/v1.0/user/devices/action', json={
    'payload': {'devices': [device(cap(MODE, 'cereals'), cap())]},
  }, headers={'X-Request-Id': 'revoke-during-state'}))
  try:
    await asyncio.wait_for(fetched.wait(), 1)
    api.app[AUTH].revoke_all()
    remaining.set()
    response = await asyncio.wait_for(pending, 1)
    assert response.status == 401, (await response.text(), rig.fake.calls)
    assert not rig.fake.calls
  finally:
    remaining.set()
    if not pending.done():
      pending.cancel()
    await asyncio.gather(pending, return_exceptions=True)
