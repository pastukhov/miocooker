# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
import asyncio
import socket
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from urllib.parse import urlsplit

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from miocooker.alice.adapter import Adapter, Journal
from miocooker.alice.bridge import BridgeClient, BridgeError
from miocooker.alice.config import AliceConfig

ON = 'devices.capabilities.on_off'
MODE = 'devices.capabilities.mode'


def cap(kind=ON, value=True):
  return {'type': kind, 'state': {'instance': 'on' if kind == ON else 'program', 'value': value}}


def device(*caps, id='miocooker-01'):
  return {'id': id, 'capabilities': list(caps)}


def result_code(result):
  value = result[0]
  if 'action_result' in value:
    return value['action_result'].get('error_code', 'DONE')
  return value['capabilities'][0]['state']['action_result'].get('error_code', 'DONE')


def live_state():
  return {
    'name': 'Мультиварка', 'language': 'ru', 'model': 'chunmi.cooker.normal2',
    'reachable': True, 'guarded_commands': 1, 'hold_running': None, 'auto_keep_warm': True,
    'programs': [
      {'id': 'jingzhu', 'name': 'Рис', 'minutes': 60, 'minutes_min': 60, 'minutes_max': 60, 'warm_after': True},
      {'id': 'cake', 'name': 'Торт', 'minutes': 40, 'minutes_min': 40, 'minutes_max': 60, 'warm_after': False},
      {'id': 'yoghurt', 'name': 'Йогурт', 'minutes': 480, 'minutes_min': 360, 'minutes_max': 720, 'warm_after': False},
      {'id': 'hold', 'name': 'Су-вид', 'minutes': 60, 'temperature_min': 32, 'temperature_max': 97},
    ],
    'state': {
      'mode': 'waiting', 'program': 'jingzhu', 'cooking': False, 'keep_warm': False,
      'temperature': 26, 'target': None, 'remaining': None, 'duration': 60,
      'updated_at': datetime.now(timezone.utc).isoformat(),
    },
  }


@pytest.fixture
async def rig(tmp_path):
  fake = SimpleNamespace(view=live_state(), calls=[], get_status=200, command_status=200,
                         command_body=None, command_delay=0, headers=[])

  async def state(request):
    fake.headers.append(dict(request.headers))
    return web.json_response(fake.view, status=fake.get_status)

  async def command(request):
    fake.calls.append(await request.json())
    fake.headers.append(dict(request.headers))
    if fake.command_delay:
      await asyncio.sleep(fake.command_delay)
    if fake.command_body is not None:
      return web.json_response(fake.command_body, status=fake.command_status)
    if fake.calls[-1]['action'] == 'start':
      fake.view['state'].update(mode='running', cooking=True, program=fake.calls[-1]['profile'])
    else:
      fake.view['state'].update(mode='waiting', cooking=False, keep_warm=False)
    return web.json_response({'status': 'ok', 'state': fake.view['state']})

  app = web.Application()
  app.add_routes([web.get('/api/state', state), web.post('/api/command', command)])
  async with TestServer(app) as server, aiohttp.ClientSession() as session:
    config = AliceConfig(
      public_url='https://cooker.example.com', client_id='test', client_secret='s'*40,
      username='owner', password_hash='unused', skill_id='11111111-2222-3333-4444-555555555555',
      callback_token='unused', database=tmp_path / 'alice.sqlite3', bridge_url=str(server.make_url('')).rstrip('/'),
      allow_start=True,  # Exercise the production HTTP budgets except explicit timeout tests.
    )
    journal = Journal(config.database)
    client = BridgeClient(session, config)
    adapter = Adapter(config, client, journal)
    yield SimpleNamespace(fake=fake, adapter=adapter, config=config, journal=journal, client=client)
    journal.close()


async def test_discovery_only_advertises_actual_allowlisted_programs(rig):
  description, state = await rig.adapter.snapshot()
  assert description['type'] == 'devices.types.cooking.multicooker'
  assert description['status_info'] == {'reportable': True}
  modes = next(c for c in description['capabilities'] if c['type'] == MODE)
  assert modes['parameters']['modes'] == [{'value': 'baking'}, {'value': 'cereals'}, {'value': 'yogurt'}]
  assert state['status'] == 'online'
  assert state['capabilities'] == [cap(value=False)]  # old menu does not arm a future start
  assert not rig.fake.calls


async def test_setup_view_preserves_discovery_after_restart(rig):
  description, _ = await rig.adapter.snapshot()
  rig.fake.view.update(setup={'phase': 'signin'}, programs=[], model=None, reachable=None, state=None)
  cached, state = await rig.adapter.snapshot()
  assert cached == description
  assert state == {'id': rig.config.device_id, 'status': 'offline'}
  restarted = Adapter(rig.config, rig.client, rig.journal)
  assert restarted.description() == description
  assert result_code(await restarted.action('setup', [device(cap(MODE, 'cereals'), cap())])) == 'DEVICE_UNREACHABLE'
  assert not rig.fake.calls


async def test_selection_does_not_heat_and_is_one_shot(rig):
  answer = await rig.adapter.action('select', [device(cap(MODE, 'cereals'))])
  assert result_code(answer) == 'DONE' and not rig.fake.calls
  query = await rig.adapter.query([{'id': rig.config.device_id}])
  assert cap(MODE, 'cereals') in query[0]['capabilities']
  answer = await rig.adapter.action('start', [device(cap())])
  assert result_code(answer) == 'DONE'
  assert len(rig.fake.calls) == 1
  sent = rig.fake.calls[0]
  assert sent['action'] == 'start' and sent['profile'] == 'jingzhu' and sent['auto_keep_warm'] is False
  assert set(sent) == {'action', 'profile', 'auto_keep_warm', 'guard'}
  assert 0 < sent['guard']['expires_at'] - datetime.now(timezone.utc).timestamp() < 3
  assert rig.fake.headers[-1]['Origin'] == rig.config.bridge_url
  rig.fake.view['state'].update(mode='waiting', cooking=False)
  assert result_code(await rig.adapter.action('again', [device(cap())])) == 'HUMAN_INVOLVEMENT_NEEDED'
  assert len(rig.fake.calls) == 1


@pytest.mark.parametrize('reverse', [True, False])
async def test_combined_program_and_on_is_order_independent(rig, reverse):
  caps = [cap(MODE, 'baking'), cap()]
  if reverse:
    caps.reverse()
  answer = await rig.adapter.action('combined', [device(*caps)])
  assert all(c['state']['action_result']['status'] == 'DONE' for c in answer[0]['capabilities'])
  assert len(rig.fake.calls) == 1 and rig.fake.calls[0]['profile'] == 'cake'
  assert 'auto_keep_warm' not in rig.fake.calls[0]


@pytest.mark.parametrize('caps,code', [
  ([cap()], 'HUMAN_INVOLVEMENT_NEEDED'),
  ([cap(MODE, 'hold'), cap()], 'INVALID_VALUE'),
  ([cap(MODE, 'rice'), cap()], 'INVALID_VALUE'),
  ([cap(MODE, 'cereals'), cap(value=1)], 'INVALID_VALUE'),
  ([cap(MODE, 'cereals'), cap(value='true')], 'INVALID_VALUE'),
  ([cap(MODE, 'cereals'), cap(value=False)], 'INVALID_ACTION'),
  ([cap(), cap(value=False)], 'INVALID_ACTION'),
  ([cap('devices.capabilities.range', 90), cap()], 'INVALID_ACTION'),
  ([cap(MODE, ['cereals']), cap()], 'INVALID_VALUE'),
])
async def test_invalid_or_unprepared_batch_never_heats(rig, caps, code):
  assert result_code(await rig.adapter.action('bad', [device(*caps)])) == code
  assert not rig.fake.calls


async def test_remote_start_disabled_but_stop_allowed(rig):
  adapter = Adapter(replace(rig.config, allow_start=False), rig.client, rig.journal)
  assert result_code(await adapter.action('no', [device(cap(MODE, 'cereals'), cap())])) == 'REMOTE_CONTROL_DISABLED'
  assert not rig.fake.calls
  assert result_code(await adapter.action('stop', [device(cap(value=False))])) == 'DONE'
  assert rig.fake.calls[0]['action'] == 'stop'


@pytest.mark.parametrize('mode', ['running', 'precook', 'autokeepwarm', 'keep_temp'])
async def test_busy_program_is_not_replaced(rig, mode):
  rig.fake.view['state'].update(mode=mode, cooking=mode in ('running', 'precook'), keep_warm=mode in ('autokeepwarm', 'keep_temp'))
  assert result_code(await rig.adapter.action('busy', [device(cap(MODE, 'cereals'), cap())])) == 'DEVICE_BUSY'
  assert not rig.fake.calls


@pytest.mark.parametrize('fault', ['offline', 'unknown', 'setup', 'stale', 'future', 'malformed', 'http', 'no-state'])
async def test_unavailable_state_never_becomes_stale_success(rig, fault):
  if fault == 'offline':
    rig.fake.view['reachable'] = False
  elif fault == 'unknown':
    rig.fake.view['reachable'] = None
  elif fault == 'setup':
    rig.fake.view['setup'] = {'phase': 'signin'}
  elif fault in ('stale', 'future'):
    delta = -300 if fault == 'stale' else 300
    rig.fake.view['state']['updated_at'] = (datetime.now(timezone.utc) + timedelta(seconds=delta)).isoformat()
  elif fault == 'malformed':
    rig.fake.view['state']['cooking'] = 'false'
  elif fault == 'http':
    rig.fake.get_status = 503
  elif fault == 'no-state':
    rig.fake.view['state'] = None
  query = await rig.adapter.query([{'id': rig.config.device_id}])
  assert query[0]['error_code'] == 'DEVICE_UNREACHABLE' and 'capabilities' not in query[0]
  assert result_code(await rig.adapter.action('unavailable', [device(cap(MODE, 'cereals'), cap())])) == 'DEVICE_UNREACHABLE'
  assert not rig.fake.calls


async def test_same_id_is_not_executed_twice_even_after_reopening_journal(rig):
  action = [device(cap(MODE, 'cereals'), cap())]
  result = await rig.adapter.action('duplicate', action)
  assert await rig.adapter.action('duplicate', action) == result
  rig.journal.close()
  rig.journal = Journal(rig.config.database)
  reopened = Adapter(rig.config, rig.client, rig.journal)
  assert await reopened.action('duplicate', action) == result
  assert len(rig.fake.calls) == 1
  assert result_code(await reopened.action('duplicate', [device(cap(value=False))])) == 'INVALID_ACTION'
  rig.journal.close()


async def test_timed_out_command_is_never_retried_and_requires_confirmed_stop(rig):
  rig.adapter.config = replace(rig.config, action_timeout=0.25)
  rig.fake.command_delay = 0.4
  result = await rig.adapter.action('timeout', [device(cap(MODE, 'cereals'), cap())])
  assert result_code(result) == 'DEVICE_UNREACHABLE'
  assert len(rig.fake.calls) == 1
  assert await rig.adapter.action('timeout', [device(cap(MODE, 'cereals'), cap())]) == result
  assert result_code(await rig.adapter.action('new-id', [device(cap(MODE, 'cereals'), cap())])) == 'HUMAN_INVOLVEMENT_NEEDED'
  rig.fake.command_delay = 0
  assert result_code(await rig.adapter.action('stop', [device(cap(value=False))])) == 'DONE'
  rig.fake.view['state'].update(mode='waiting', cooking=False)
  assert result_code(await rig.adapter.action('after-stop', [device(cap(MODE, 'baking'), cap())])) == 'DONE'


async def test_unknown_device_never_reaches_gateway(rig):
  assert (await rig.adapter.query([{'id': 'foreign'}]))[0]['error_code'] == 'DEVICE_NOT_FOUND'
  assert result_code(await rig.adapter.action('unknown-id', [device(cap(), id='foreign')])) == 'DEVICE_NOT_FOUND'
  assert not rig.fake.calls and not rig.fake.headers


async def test_guard_extension_required_before_start(rig):
  rig.fake.view.pop('guarded_commands')
  assert result_code(await rig.adapter.action('old', [device(cap(MODE, 'cereals'), cap())])) == 'NOT_SUPPORTED_IN_CURRENT_MODE'
  assert not rig.fake.calls


async def test_gateway_error_is_mapped_without_leaking_internal_message(rig):
  rig.fake.command_status = 502
  rig.fake.command_body = {'status': 'failed', 'error_code': 'DEVICE_BUSY', 'error': 'secret token and internal IP'}
  answer = await rig.adapter.action('raced', [device(cap(MODE, 'cereals'), cap())])
  assert result_code(answer) == 'DEVICE_BUSY'
  assert 'secret' not in str(answer)


async def test_selection_expires_and_restart_does_not_arm_a_start(rig, monkeypatch):
  await rig.adapter.action('choose', [device(cap(MODE, 'cereals'))])
  rig.adapter.selected_until = 0
  assert result_code(await rig.adapter.action('expired', [device(cap())])) == 'HUMAN_INVOLVEMENT_NEEDED'
  await rig.adapter.action('choose-again', [device(cap(MODE, 'cereals'))])
  restarted = Adapter(rig.config, rig.client, rig.journal)
  assert result_code(await restarted.action('restart', [device(cap())])) == 'HUMAN_INVOLVEMENT_NEEDED'


async def test_actual_hold_is_not_reported_as_yogurt(rig):
  rig.fake.view['state'].update(mode='running', cooking=True, program='yoghurt', target=60)
  rig.fake.view['hold_running'] = {'temperature': 60, 'minutes': 60}
  query = await rig.adapter.query([{'id': rig.config.device_id}])
  assert query[0]['capabilities'] == [cap(value=True)]


async def test_concurrent_duplicate_actions_start_only_once(rig):
  actions = [device(cap(MODE, 'cereals'), cap())]
  first, second = await asyncio.gather(rig.adapter.action('same', actions), rig.adapter.action('same', actions))
  assert first == second and len(rig.fake.calls) == 1


async def test_lock_wait_does_not_extend_command_deadline(rig):
  rig.adapter.config = replace(rig.config, action_timeout=0.25)
  await rig.adapter.lock.acquire()
  task = asyncio.create_task(rig.adapter.action('queued', [device(cap(MODE, 'cereals'), cap())]))
  await asyncio.sleep(rig.adapter.config.action_timeout - 0.02)
  rig.adapter.lock.release()
  assert result_code(await task) == 'DEVICE_UNREACHABLE'
  assert not rig.fake.calls


@pytest.mark.parametrize('bad', [None, 'false', 0])
async def test_malformed_warm_after_never_inherits_saved_keep_warm(rig, bad):
  rig.fake.view['programs'][0]['warm_after'] = bad
  assert result_code(await rig.adapter.action('bad-warm', [device(cap(MODE, 'cereals'), cap())])) == 'DEVICE_UNREACHABLE'
  assert not rig.fake.calls


@pytest.mark.parametrize('programs', [None, {}, 'bad', [{'id': 'jingzhu'}]])
async def test_cached_catalog_does_not_authorize_start_with_malformed_live_catalog(rig, programs):
  await rig.adapter.snapshot()
  rig.fake.view['programs'] = programs
  assert result_code(await rig.adapter.action('bad-catalog', [device(cap(MODE, 'cereals'), cap())])) == 'DEVICE_UNREACHABLE'
  assert not rig.fake.calls


@pytest.fixture
def resolver(monkeypatch):
  """What names answer with, in the shape getaddrinfo returns; every lookup of them is counted."""
  answers, lookups = {}, []
  previous = socket.getaddrinfo

  def lookup(host, *args, **options):
    if host not in answers:
      return previous(host, *args, **options)
    lookups.append(host)
    return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 0))
            for ip in answers[host]]

  monkeypatch.setattr(socket, "getaddrinfo", lookup)
  return SimpleNamespace(answers=answers, lookups=lookups)


async def test_a_gateway_named_by_its_service_is_asked_by_an_address(rig, resolver):
  port = urlsplit(rig.config.bridge_url).port
  await rig.client.state()
  assert resolver.lookups == []  # a literal address is never looked up
  resolver.answers["miocooker"] = ["8.8.8.8", "127.0.0.1"]  # a public answer is passed over
  config = replace(rig.config, bridge_url=f"http://miocooker:{port}")
  client = BridgeClient(rig.client.session, config)
  assert await client.state() and await client.state()
  assert resolver.lookups == ["miocooker"]  # found once, then remembered
  # The gateway takes a literal address for the Host header, and the page's origin for a command.
  assert rig.fake.headers[-1]["Host"] == f"127.0.0.1:{port}"
  await client.command({"action": "stop"}, timeout=2)
  assert rig.fake.headers[-1]["Origin"] == f"http://127.0.0.1:{port}"
  assert all("miocooker" not in str(headers) for headers in rig.fake.headers)
  resolver.answers["gateway"] = ["fd12:3456:789a::10"]
  assert await BridgeClient(rig.client.session, replace(config, bridge_url="http://gateway")).origin(1.0) == (
    "http://[fd12:3456:789a::10]")


async def test_a_name_that_answers_with_no_local_address_is_never_asked(rig, resolver):
  resolver.answers["miocooker"] = ["8.8.8.8", "2001:4860:4860::8888"]
  client = BridgeClient(rig.client.session, replace(rig.config, bridge_url="http://miocooker:8098"))
  with pytest.raises(BridgeError):
    await client.state()
  resolver.answers["miocooker"] = []
  with pytest.raises(BridgeError):  # nothing answers the name at all
    await client.state()
  assert not rig.fake.headers


async def test_a_name_is_resolved_again_once_the_gateway_stopped_answering(rig, resolver, monkeypatch):
  resolver.answers["miocooker"] = ["127.0.0.1"]
  port = urlsplit(rig.config.bridge_url).port
  client = BridgeClient(rig.client.session, replace(rig.config, bridge_url=f"http://miocooker:{port}"))
  session, request = rig.client.session, rig.client.session.request
  await client.state()

  def gone(*args, **options):
    raise aiohttp.ClientConnectionError("the gateway's container was started again")

  monkeypatch.setattr(session, "request", gone)
  with pytest.raises(BridgeError):
    await client.state()
  monkeypatch.setattr(session, "request", request)
  await client.state()
  assert resolver.lookups == ["miocooker", "miocooker"]
