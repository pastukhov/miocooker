# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""Yandex REST contract and lifecycle of the private provider."""

import asyncio
import hmac
import json
import logging
import sqlite3
from time import monotonic

import aiohttp
from aiohttp import web

from ..metrics import Alice, CONTENT_TYPE, route
from .adapter import Adapter, AuthorizationRevoked, Journal
from .auth import OAuthStore, install_oauth, printable
from .bridge import BridgeClient
from .notifications import Notifier

LOG = logging.getLogger(__name__)
AUTH = web.AppKey("alice_auth", OAuthStore)
ADAPTER = web.AppKey("alice_adapter", Adapter)
METRICS = web.AppKey("alice_metrics", Alice)
MAX_BYTES = 16384
HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
           "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer"}


class CallbackReadiness:
  """Token issuance precedes discovery; Yandex must first learn this user ID.

  Readiness survives process restarts but not account relinking. A fresh
  discovery also lets the operator resume callbacks after correcting a failed
  initial setup, without spinning on UNKNOWN_USER or BAD_REQUEST responses.
  """

  def __init__(self, auth, journal, interval):
    self.auth, self.journal, self.interval = auth, journal, interval
    self._auth_generation = auth.generation
    self._epoch = 0
    self._ready_after = monotonic() + interval

  def generation(self):
    generation = self.auth.generation
    if generation != self._auth_generation:
      self._auth_generation = generation
      self._epoch += 1
    return self._epoch

  def is_ready(self):
    return (self.auth.is_linked() and monotonic() >= self._ready_after
            and self.journal.get("discovered_generation", -1) == self.auth.generation)

  def discovered(self):
    self.generation()
    self.journal.put("discovered_generation", self.auth.generation)
    self._epoch += 1
    # Leave a complete polling interval for the platform to process discovery.
    self._ready_after = monotonic() + self.interval


def _pairs(pairs):
  result = dict(pairs)
  if len(result) != len(pairs):
    raise ValueError("Duplicate JSON field")
  return result


def _invalid_constant(value):
  raise ValueError("Non-finite JSON number")


def _unmatched(request, status):
  """A request that found no route is otherwise invisible, and a token URL typed
  wrong in the developer console lands exactly here. Ordinary GETs stay out."""
  if request.method != "GET" or request.path.startswith(("/oauth", "/token", "/v1.0")):
    LOG.warning("No route: %s %s answered %d (User-Agent: %s)", request.method, printable(request.path, 120), status,
                printable(request.headers.get("User-Agent", ""), 80) or "-")


async def _json(request):
  if request.content_type != "application/json":
    raise web.HTTPUnsupportedMediaType()
  try:
    value = json.loads(await request.read(), object_pairs_hook=_pairs, parse_constant=_invalid_constant)
  except (ValueError, RecursionError, UnicodeError):
    raise web.HTTPBadRequest(text="Invalid JSON") from None
  if not isinstance(value, dict):
    raise web.HTTPBadRequest(text="Expected a JSON object")
  return value


def _devices(body, *, action=False):
  value = body.get("payload") if action else body
  if not isinstance(value, dict):
    raise web.HTTPBadRequest(text="Missing payload")
  devices = value.get("devices")
  if not isinstance(devices, list) or not 1 <= len(devices) <= 8:
    raise web.HTTPBadRequest(text="Expected one to eight devices")
  ids = set()
  for item in devices:
    if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not 1 <= len(item["id"]) <= 128:
      raise web.HTTPBadRequest(text="Invalid device ID")
    if item["id"] in ids:
      raise web.HTTPBadRequest(text="Duplicate device")
    ids.add(item["id"])
  if action:
    try:
      Adapter.validate_actions(devices)
    except ValueError:
      raise web.HTTPBadRequest(text="Invalid capabilities") from None
    # Keep errors within the platform's response size limit, before any effect.
    caps = [c for d in devices for c in d["capabilities"]]
    if len(caps) > 8 or any(len(c["type"]) > 64 or len(c["state"]["instance"]) > 64 for c in caps):
      raise web.HTTPBadRequest(text="Too many capabilities or oversized names")
  return devices


def create_app(config, *, background=True):
  auth = OAuthStore(config.database, config.user_id)
  journal = Journal(config.database)
  readiness = CallbackReadiness(auth, journal, config.poll_interval)
  metrics = Alice()

  @web.middleware
  async def protection(request, handler):
    began, path, status = monotonic(), route(request), 500
    try:
      is_health = request.method == "HEAD" and request.path in ("/v1.0", "/v1.0/")
      if request.path.startswith("/v1.0") and not is_health:
        credentials = request.headers.getall("Authorization", [])
        parts = credentials[0].split() if len(credentials) == 1 else []
        if len(parts) != 2 or parts[0].lower() != "bearer" or not auth.authorize_access(parts[1]):
          raise web.HTTPUnauthorized(headers={"WWW-Authenticate": "Bearer"})
        ids = request.headers.getall("X-Request-Id", [])
        if len(ids) != 1 or not 1 <= len(ids[0]) <= 128 or any(not 33 <= ord(c) <= 126 for c in ids[0]):
          raise web.HTTPBadRequest(text="X-Request-Id is required")
        LOG.info("Yandex %s %s request_id=%s", request.method, request.path, ids[0])
      response = await handler(request)
      status = response.status
    except web.HTTPException as error:
      error.headers.update(HEADERS)
      status = error.status
      if error.status in (404, 405):
        _unmatched(request, error.status)
      raise
    except AuthorizationRevoked:
      status = 401
      raise web.HTTPUnauthorized(headers={**HEADERS, "WWW-Authenticate": "Bearer"}) from None
    except (sqlite3.Error, OSError):
      LOG.error("Alice local storage unavailable")
      response = web.json_response({"error": "Internal error"}, status=500)
    finally:
      # Every request is counted, the refused ones too: a route is named by the code, never by the request.
      metrics.served(request.method, path, status, monotonic() - began)
    # A header chosen further in is kept: the login form sends its own Referrer-Policy.
    response.headers.update({name: value for name, value in HEADERS.items() if name not in response.headers})
    return response

  app = web.Application(middlewares=[protection], client_max_size=MAX_BYTES)
  app[AUTH] = auth
  app[METRICS] = metrics
  install_oauth(app, config, auth, metrics)

  async def resources(application):
    task = None
    try:
      async with aiohttp.ClientSession(trust_env=False) as session:
        notifier = None
        adapter = Adapter(config, BridgeClient(session, config, metrics), journal)
        application[ADAPTER] = adapter
        if background:
          notifier = Notifier(
            session, skill_id=config.skill_id, token=config.callback_token, user_id=config.user_id,
            get_snapshot=adapter.snapshot, is_linked=readiness.is_ready, generation=readiness.generation,
            interval=config.poll_interval, metrics=metrics,
          )
          task = asyncio.create_task(notifier.run())
        metrics.watch(adapter, auth, notifier)
        try:
          yield
        finally:
          if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    finally:
      journal.close()
      auth.close()

  app.cleanup_ctx.append(resources)

  def envelope(request, **payload):
    return web.json_response({"request_id": request.headers["X-Request-Id"], "payload": payload})

  async def health(request):
    return web.Response(status=200)

  async def discovery(request):
    request.app[METRICS].discoveries.add()
    device, _ = await request.app[ADAPTER].snapshot()
    modes = next((c["parameters"]["modes"] for c in device["capabilities"]
                  if c.get("parameters", {}).get("instance") == "program"), [])
    LOG.info("Discovery response programs=%s", ",".join(mode["value"] for mode in modes))
    readiness.discovered()
    devices = [device]
    if any(mode["value"] == "vacuum" for mode in modes):
      devices.append(request.app[ADAPTER].duration_description())
    devices.extend(request.app[ADAPTER].recipe_descriptions())
    LOG.info("Discovery devices: %s", ", ".join(d["name"] for d in devices))
    return envelope(request, user_id=config.user_id, devices=devices)

  async def query(request):
    devices = _devices(await _json(request))
    answers = await request.app[ADAPTER].query(devices)
    request.app[METRICS].asked(answers)
    return envelope(request, devices=answers)

  async def action(request):
    devices = _devices(await _json(request), action=True)
    token = request.headers["Authorization"].split()[1]
    adapter = request.app[ADAPTER]
    result = await adapter.action(
      request.headers["X-Request-Id"], devices, authorized=lambda: auth.authorize_access(token),
    )
    request.app[METRICS].commanded(adapter, devices, result)
    return envelope(request, devices=result)

  async def unlink(request):
    adapter = request.app[ADAPTER]
    async with adapter.lock:
      auth.revoke_all()
      adapter.reset_selection()
    return web.json_response({"request_id": request.headers["X-Request-Id"]})

  async def scrape(request):
    # The port a reverse proxy publishes gives the numbers only to whoever knows the token;
    # anyone else sees what a request without a route sees.
    scheme, _, presented = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not presented.isascii() or not hmac.compare_digest(
        presented, config.metrics_token):
      raise web.HTTPNotFound()
    return web.Response(body=request.app[METRICS].read().encode("utf-8"), headers={"Content-Type": CONTENT_TYPE})

  app.add_routes([
    web.head("/v1.0", health), web.head("/v1.0/", health),
    web.get("/v1.0/user/devices", discovery), web.post("/v1.0/user/devices/query", query),
    web.post("/v1.0/user/devices/action", action), web.post("/v1.0/user/unlink", unlink),
  ])
  if config.metrics_token:
    app.add_routes([web.get("/metrics", scrape)])
  return app
