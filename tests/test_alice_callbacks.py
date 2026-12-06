# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""Do not notify a Yandex user before discovery has introduced that user."""

import asyncio
from dataclasses import replace

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from miocooker.alice import server
from miocooker.alice.auth import REDIRECT_URI
from miocooker.alice.notifications import Notifier
from test_alice_adapter import rig


async def test_callbacks_wait_for_discovery_and_resume_after_restart(rig, monkeypatch):
  received = []

  async def callback(request):
    received.append(await request.json())
    return web.json_response({}, status=202)

  fake_yandex = web.Application()
  fake_yandex.router.add_post('/api/v1/skills/{skill}/callback/{kind}', callback)
  config = replace(rig.config, poll_interval=0.02)
  async with TestServer(fake_yandex) as callback_api:
    monkeypatch.setattr(server, 'Notifier', lambda session, **options: Notifier(
      session, base_url=str(callback_api.make_url('')).rstrip('/'), **options,
    ))
    async with TestClient(TestServer(server.create_app(config))) as api:
      auth = api.app[server.AUTH]
      code = auth.issue_code({'client_id': config.client_id, 'redirect_uri': REDIRECT_URI, 'challenge': None})
      token = auth.exchange_code(code, config.client_id, REDIRECT_URI, '')['access_token']
      headers = {'Authorization': 'Bearer ' + token, 'X-Request-Id': 'discovery'}
      await asyncio.sleep(0.08)
      assert not received  # the account has a token, but Yandex has not received user_id yet
      assert (await api.get('/v1.0/user/devices', headers=headers)).status == 200
      async with asyncio.timeout(1):
        while not received:
          await asyncio.sleep(0.01)
      assert received[0]['payload']['user_id'] == config.user_id
      assert received[0]['payload']['devices'][0]['status'] == 'online'
      await asyncio.sleep(0.06)
      assert len(received) == 1
    async with TestClient(TestServer(server.create_app(config))) as restarted:
      async with asyncio.timeout(1):
        while len(received) < 2:
          await asyncio.sleep(0.01)
      assert (await restarted.post('/v1.0/user/unlink', headers=headers)).status == 200
      size = len(received)
      rig.fake.view['reachable'] = False
      await asyncio.sleep(0.08)
      assert len(received) == size
