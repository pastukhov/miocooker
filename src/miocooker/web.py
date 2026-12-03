# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""The web interface of the bridge: one page, its assets and a small JSON API.

Requests are accepted only for the address the server listens on and commands
only from the page it serves, in the manner of mqtt-camera-frontend.
"""

import asyncio
import ipaddress
import json
import logging
from importlib.resources import files
from urllib.parse import urlsplit

from aiohttp import web

from . import labels, profiles

LOG = logging.getLogger(__name__)

COMMAND_WAIT = 60.0
MAX_COMMAND_BYTES = 2048
ACTIONS = ("start", "stop")
RUNNING = web.AppKey("running", set)
HEADERS = {
  "Cache-Control": "no-store",
  "X-Content-Type-Options": "nosniff",
  "Cross-Origin-Resource-Policy": "same-origin",
  "Content-Security-Policy": (
    "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; "
    "object-src 'none'; base-uri 'none'; form-action 'none'"
  ),
}


def compact(value, **options) -> str:
  return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def view(bridge, config) -> dict:
  """Everything the page needs: identity, reachability, state and the programs."""
  language = "ru" if config.language == "ru" else "en"
  russian = language == "ru"
  offered = profiles.PROFILES[profiles.group_for_model(bridge.cooker.model)]

  def describe(program: str, profile: str) -> dict:
    known, times = profiles.PROGRAMS[program], profiles.profile_times(profile)
    return {
      "id": program,
      "name": known.name_ru if russian else known.name,
      "description": known.description_ru if russian else known.description,
      "minutes": times.minutes, "minutes_min": times.minutes_min, "minutes_max": times.minutes_max,
      "duration": labels.duration_text(times.minutes, language=language),
      "duration_range": (
        labels.duration_text(times.minutes_min, times.minutes_max, language) if times.settable else None
      ),
    }

  return {
    "name": config.name, "language": config.language, "model": bridge.cooker.model,
    "reachable": bridge.reachable, "state": bridge.state,
    "programs": [describe(program, profile) for program, profile in offered.items()],
  }


def listen_address(host: str):
  return ipaddress.ip_address("127.0.0.1" if host == "localhost" else host)


def host_allowed(host: str, address, port: int) -> bool:
  """A request must name the address the server listens on.

  On a wildcard bind every literal address of the machine is accepted, but
  never a name: a name is what DNS rebinding attacks are made of.
  """
  parts = urlsplit("//" + host)
  try:
    shown = parts.port
  except ValueError:
    return False
  if shown is not None and shown != port:
    return False
  if parts.netloc != host:  # nothing but host and port, such as a path or a query
    return False
  name = parts.hostname
  if name is None or parts.username or parts.password or parts.path or parts.query:
    return False
  if name == "localhost":
    return address.is_unspecified or address.is_loopback
  try:
    literal = ipaddress.ip_address(name)
  except ValueError:
    return False
  return address.is_unspecified or literal == address


def create_app(bridge, broker, config) -> web.Application:
  """The page, its files and the API for one bridge; `broker` receives command results."""
  address, port = listen_address(config.web_host), config.web_port
  running: set[asyncio.Task] = set()

  @web.middleware
  async def check_host(request, handler):
    """Answer only to the address the server listens on, which blocks DNS rebinding."""
    try:
      if not host_allowed(request.host, address, port):
        raise web.HTTPForbidden()
      response = await handler(request)
    except web.HTTPException as error:
      error.headers.update(HEADERS)  # refusals carry the protective headers too
      raise
    response.headers.update(HEADERS)
    return response

  app = web.Application(middlewares=[check_host], client_max_size=MAX_COMMAND_BYTES)
  assets = files("miocooker").joinpath("static")

  def asset(name: str, content_type: str):
    async def get(request):
      return web.Response(body=assets.joinpath(name).read_bytes(), content_type=content_type)
    return get

  async def state(request):
    return web.Response(text=compact(view(bridge, config)), content_type="application/json")

  async def command(request):
    if request.headers.get("Origin") != f"http://{request.host}":
      raise web.HTTPForbidden()
    if request.content_type != "application/json":
      raise web.HTTPUnsupportedMediaType()
    try:
      values = await request.json()
      if not isinstance(values, dict) or values.get("action") not in ACTIONS:
        raise ValueError
      action = values["action"]
      if action == "start":
        # Only built-in programs start from the page; raw profiles stay with MQTT and the CLI.
        known = profiles.PROFILES[profiles.group_for_model(bridge.cooker.model)]
        if set(values) - {"action", "profile", "minutes"} or values.get("profile") not in known:
          raise ValueError
        if "minutes" in values:
          # Another duration only within what the program allows; the bridge checks again.
          minutes, times = values["minutes"], profiles.profile_times(known[values["profile"]])
          if type(minutes) is not int or not times.settable or not times.minutes_min <= minutes <= times.minutes_max:
            raise ValueError
      elif set(values) != {"action"}:
        raise ValueError
    except (ValueError, RecursionError):
      return web.json_response({"status": "invalid_command"}, status=400)
    if bridge.reachable is False:
      return web.json_response({"status": "unreachable"}, status=503)
    # The command runs to its end even when the page stops waiting, so its result
    # is published to MQTT all the same.
    task = asyncio.create_task(bridge.run_command(broker, compact(values).encode()))
    running.add(task)
    task.add_done_callback(running.discard)
    done, _ = await asyncio.wait({task}, timeout=COMMAND_WAIT)
    if not done:
      return web.json_response({"status": "timeout"}, status=504)
    result = task.result()
    if result["ok"]:
      return web.Response(
        text=compact({"status": "ok", "state": result["state"]}), content_type="application/json",
      )
    return web.json_response({"status": "failed", "error": result["error"]}, status=502)

  app[RUNNING] = running
  app.add_routes([
    web.get("/", asset("index.html", "text/html")),
    web.get("/app.js", asset("app.js", "text/javascript")),
    web.get("/style.css", asset("style.css", "text/css")),
    web.get("/golos-text-cyrillic.woff2", asset("golos-text-cyrillic.woff2", "font/woff2")),
    web.get("/golos-text-latin.woff2", asset("golos-text-latin.woff2", "font/woff2")),
    web.get("/api/state", state),
    web.post("/api/command", command),
  ])
  return app


async def serve(bridge, broker, config) -> None:
  """Serve until cancelled. A port that cannot be taken is logged, not fatal to the bridge."""
  app = create_app(bridge, broker, config)
  runner = web.AppRunner(app, shutdown_timeout=2, access_log=None)
  try:
    await runner.setup()
    try:
      await web.TCPSite(runner, config.web_host, config.web_port).start()
    except OSError as error:
      LOG.error(
        "Web interface is off: cannot listen on %s port %s (%s)",
        config.web_host, config.web_port, error.strerror or type(error).__name__,
      )
      return
    LOG.info(
      "Web interface on http://localhost:%s%s", config.web_port,
      "" if listen_address(config.web_host).is_loopback else " and the other addresses of this machine",
    )
    await asyncio.Future()
  finally:
    # A command that is still running ends with the bridge.
    for task in list(app[RUNNING]):
      task.cancel()
    await asyncio.gather(*app[RUNNING], return_exceptions=True)
    await runner.cleanup()
