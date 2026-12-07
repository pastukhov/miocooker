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
import math
from importlib.resources import files
from time import monotonic, time
from urllib.parse import urlsplit

from aiohttp import web

from . import labels, metrics, profiles, recipes

LOG = logging.getLogger(__name__)

COMMAND_WAIT = 60.0
MAX_COMMAND_BYTES = 2048
ACTIONS = ("start", "stop", "hold", "settings")
GUARD_MAX_SECONDS = 3.0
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


def command_guard_deadline(command: dict) -> float | None:
  """Validate the optional short-lived guard, shared by HTTP and the bridge.

  It is deliberately narrower than normal local commands: only a factory
  program with its default duration, or a stop. The bridge checks live state
  under its command lock before sending a guarded start.
  """
  if "guard" not in command:
    return None
  guard = command["guard"]
  if not isinstance(guard, dict) or set(guard) != {"expires_at"}:
    raise ValueError("guard must contain only expires_at")
  expires = guard["expires_at"]
  try:
    valid_time = type(expires) in (int, float) and math.isfinite(expires)
  except OverflowError:
    valid_time = False
  if not valid_time or expires > time() + GUARD_MAX_SECONDS:
    raise ValueError("guard expires_at must be a finite timestamp within three seconds")
  action = command.get("action")
  allowed = {"action", "guard", "request_id"}
  if action == "start":
    allowed |= {"profile", "auto_keep_warm"}
    profile = command.get("profile")
    if not isinstance(profile, str) or profile not in profiles.PROGRAMS:
      raise ValueError("guarded start requires a factory program id")
    if "auto_keep_warm" in command and type(command["auto_keep_warm"]) is not bool:
      raise ValueError("auto_keep_warm must be boolean")
    if profile in profiles.MANUAL_RECIPES:
      # The multicooker: a water temperature and a time, as the hold takes them; the bridge checks both.
      allowed |= {"temperature", "minutes"}
      if any(key in command and type(command[key]) is not int for key in ("temperature", "minutes")):
        raise ValueError("guarded start of this recipe requires integer temperature and minutes")
    elif {"temperature", "minutes"} & set(command):
      raise ValueError("this recipe takes neither a temperature nor a time")
  elif action == "hold":
    allowed |= {"temperature", "minutes"}
    if set(command) - allowed or any(type(command.get(key)) is not int for key in ("temperature", "minutes")):
      raise ValueError("guarded hold requires integer temperature and minutes")
  elif action != "stop":
    raise ValueError("guard is only supported for start, hold and stop")
  if set(command) - allowed:
    raise ValueError("unsupported guarded command fields")
  return float(expires)


def view(bridge, config) -> dict:
  """Everything the page needs: identity, reachability, state and the programs.

  The constant-temperature hold comes after the built-in programs as one more
  choice, with its own limits. While no cooker is configured the page shows
  the sign-in to Xiaomi Home instead, and nothing else is known yet.
  """
  if bridge.setup is not None:
    return {
      "name": config.name, "language": config.language, "model": None,
      "reachable": None, "state": None, "programs": [], "hold_running": None,
      "setup": bridge.setup.view(), "guarded_commands": 1,
    }
  language = "ru" if config.language == "ru" else "en"
  russian = language == "ru"
  group = profiles.group_for_model(bridge.cooker.model)
  offered = profiles.PROFILES[group]
  low, high = config.water_targets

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
      "schedule": profiles.can_schedule(profile),  # whether the page offers a later start
      "warm_after": profiles.can_keep_warm(profile),  # and keeping the dish warm afterwards
    }

  # The time and the water temperature the page offers are those of the hold's dish.
  dish = recipes.RECIPES[profiles.HOLD.id]
  sous_vide = {
    "id": profiles.HOLD.id,
    "name": profiles.HOLD.name_ru if russian else profiles.HOLD.name,
    "description": profiles.HOLD.description_ru if russian else profiles.HOLD.description,
    "minutes": dish.minutes, "temperature": dish.temperature,
    "temperature_min": low, "temperature_max": high,
    "minutes_min": profiles.HOLD_MINUTES[0], "minutes_max": profiles.HOLD_MINUTES[1],
  }
  def recipe(recipe_id: str) -> dict:
    # A dish that is a hold: its water temperature and time, the multicooker's chosen by the cook.
    known, (water, minutes) = profiles.PROGRAMS[recipe_id], profiles.HOLD_RECIPES[recipe_id]
    manual = recipe_id in profiles.MANUAL_RECIPES
    return {
      "id": recipe_id,
      "name": known.name_ru if russian else known.name,
      "description": known.description_ru if russian else known.description,
      "minutes": minutes, "minutes_min": profiles.HOLD_MINUTES[0], "minutes_max": profiles.HOLD_MINUTES[1],
      "duration": labels.duration_text(minutes, language=language),
      "temperature_min": low if manual else water, "temperature_max": high if manual else water,
      "temperature": water,
      "schedule": False, "warm_after": False,
    }

  def steps(recipe_id: str) -> dict:
    # A recipe in steps: the gateway starts each step as the cooker ends the one before.
    known = profiles.PROGRAMS[recipe_id]
    total = sum(minutes for _, _, minutes in profiles.CHAIN_RECIPES[recipe_id])
    return {
      "id": recipe_id,
      "name": known.name_ru if russian else known.name,
      "description": known.description_ru if russian else known.description,
      "minutes": total, "minutes_min": total, "minutes_max": total,
      "duration": labels.duration_text(total, language=language),  # what the page writes for a fixed time
      "schedule": False, "warm_after": False,
    }

  # The pressure models keep another layout and offer no hold.
  choices = [describe(program, profile) for program, profile in offered.items()]
  if profiles.holds(group):
    choices.append(sous_vide)
    choices.extend(recipe(recipe_id) for recipe_id in profiles.HOLD_RECIPES)
    choices.extend(steps(recipe_id) for recipe_id in profiles.CHAIN_RECIPES)
  return {
    "name": config.name, "language": config.language, "model": bridge.cooker.model,
    "reachable": bridge.reachable, "state": bridge.state,
    "programs": choices,
    "hold_running": bridge.hold,
    "auto_keep_warm": bridge.auto_keep_warm,  # the saved setting the page switches
    "guarded_commands": 1, "guarded_hold": True,
  }


def recipe_book(bridge, config) -> dict:
  """The dish of every program the page offers, in its amounts for the bowl of the cooker.

  It is asked for apart from the state: a dish does not change while the
  cooker does.
  """
  language = "ru" if config.language == "ru" else "en"
  dishes = {}
  for program in view(bridge, config)["programs"]:
    dish = recipes.recipe_for(program["id"], config.bowl_litres, language)
    if dish is not None:
      dishes[program["id"]] = dish
  return {
    "language": config.language, "bowl_litres": config.bowl_litres,
    "bowl": recipes.bowl_text(config.bowl_litres, language), "recipes": dishes,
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
    began, route, status = monotonic(), metrics.route(request), 500
    try:
      if not host_allowed(request.host, address, port):
        raise web.HTTPForbidden()
      response = await handler(request)
      response.headers.update(HEADERS)
      status = response.status
      return response
    except web.HTTPException as error:
      error.headers.update(HEADERS)  # refusals carry the protective headers too
      status = error.status
      raise
    finally:
      # Every request is counted, the refused ones too: a route is named by the code, never by the request.
      bridge.metrics.served(request.method, route, status, monotonic() - began)

  app = web.Application(middlewares=[check_host], client_max_size=MAX_COMMAND_BYTES)
  assets = files("miocooker").joinpath("static")

  def asset(name: str, content_type: str):
    async def get(request):
      return web.Response(body=assets.joinpath(name).read_bytes(), content_type=content_type)
    return get

  async def state(request):
    return web.Response(text=compact(view(bridge, config)), content_type="application/json")

  async def dishes(request):
    return web.Response(text=compact(recipe_book(bridge, config)), content_type="application/json")

  async def scrape(request):
    """The numbers of the gateway, for whoever collects them."""
    return web.Response(body=bridge.metrics.read(bridge, broker).encode("utf-8"),
                        headers={"Content-Type": metrics.CONTENT_TYPE})

  async def command(request):
    if request.headers.get("Origin") != f"http://{request.host}":
      raise web.HTTPForbidden()
    if request.content_type != "application/json":
      raise web.HTTPUnsupportedMediaType()
    if bridge.setup is not None:
      # No cooker to command yet: the page is signing in to find one.
      return web.json_response({"status": "setup"}, status=503)
    try:
      values = await request.json()
      if not isinstance(values, dict) or values.get("action") not in ACTIONS:
        raise ValueError
      action = values["action"]
      deadline = command_guard_deadline(values)
      guarded_fields = {"guard", "request_id"} if deadline is not None else set()
      if action == "start" and values.get("profile") in profiles.HOLD_RECIPES and profiles.holds(
          profiles.group_for_model(bridge.cooker.model)):
        # A hold recipe: its time and, for the multicooker, its water temperature; the bridge checks both again.
        manual = values["profile"] in profiles.MANUAL_RECIPES
        if set(values) - {"action", "profile", "minutes"} - ({"temperature"} if manual else set()) - guarded_fields:
          raise ValueError
        if "minutes" in values and (type(values["minutes"]) is not int
                                    or not profiles.HOLD_MINUTES[0] <= values["minutes"] <= profiles.HOLD_MINUTES[1]):
          raise ValueError
        low, high = config.water_targets
        if "temperature" in values and (type(values["temperature"]) is not int
                                        or not low <= values["temperature"] <= high):
          raise ValueError
      elif action == "start" and values.get("profile") in profiles.CHAIN_RECIPES and profiles.holds(
          profiles.group_for_model(bridge.cooker.model)):
        # A recipe in steps: it takes nothing but its name; the gateway runs its steps.
        if set(values) - {"action", "profile"} - guarded_fields:
          raise ValueError
      elif action == "start":
        # Only built-in programs start from the page; raw profiles stay with MQTT and the CLI.
        known = profiles.PROFILES[profiles.group_for_model(bridge.cooker.model)]
        if (set(values) - {"action", "profile", "minutes", "delay", "auto_keep_warm"} - guarded_fields
            or values.get("profile") not in known):
          raise ValueError
        if "minutes" in values:
          # Another duration only within what the program allows; the bridge checks again.
          minutes, times = values["minutes"], profiles.profile_times(known[values["profile"]])
          if type(minutes) is not int or not times.settable or not times.minutes_min <= minutes <= times.minutes_max:
            raise ValueError
        if "delay" in values:
          # A later start only for a program that takes one; the bridge checks the time again.
          delay = values["delay"]
          if type(delay) is not int or delay < 1 or not profiles.can_schedule(known[values["profile"]]):
            raise ValueError
        if "auto_keep_warm" in values and (
          type(values["auto_keep_warm"]) is not bool or not profiles.can_keep_warm(known[values["profile"]])
        ):
          # Keeping warm afterwards only for a program that may; the bridge checks again.
          raise ValueError
      elif action == "hold":
        # A water temperature and a time; the bridge checks both again, the temperature for the sensor.
        if set(values) - {"action", "temperature", "minutes"} - guarded_fields:
          raise ValueError
        target, minutes = values.get("temperature"), values.get("minutes")
        low, high = config.water_targets
        if (type(target) is not int or not low <= target <= high
            or type(minutes) is not int
            or not profiles.HOLD_MINUTES[0] <= minutes <= profiles.HOLD_MINUTES[1]):
          raise ValueError
      elif action == "settings":
        # The saved setting of the gateway; it needs no cooker, so it is answered while the cooker is away too.
        if set(values) != {"action", "auto_keep_warm"} or type(values["auto_keep_warm"]) is not bool:
          raise ValueError
      elif set(values) - guarded_fields != {"action"}:
        raise ValueError
    except (ValueError, RecursionError):
      return web.json_response({"status": "invalid_command"}, status=400)
    if bridge.reachable is False and action != "settings":
      return web.json_response({"status": "unreachable"}, status=503)
    # The command runs to its end even when the page stops waiting, so its result
    # is published to MQTT all the same.
    task = asyncio.create_task(bridge.run_command(broker, compact(values).encode(), source="page"))
    running.add(task)
    task.add_done_callback(running.discard)
    done, _ = await asyncio.wait({task}, timeout=COMMAND_WAIT)
    if not done:
      return web.json_response({"status": "timeout"}, status=504)
    result = task.result()
    if result["ok"]:
      # A start that kept warm or not, and a changed setting, name the value the gateway now goes by.
      extra = {"auto_keep_warm": result["auto_keep_warm"]} if "auto_keep_warm" in result else {}
      return web.Response(
        text=compact({"status": "ok", "state": result["state"], **extra}), content_type="application/json",
      )
    extra = {"error_code": result["error_code"]} if "error_code" in result else {}
    return web.json_response({"status": "failed", "error": result["error"], **extra}, status=502)

  async def setup_code(request):
    """The QR code on offer; it changes whenever the account service issues a new one."""
    png = bridge.setup.code
    if png is None:
      raise web.HTTPNotFound()
    return web.Response(body=png, content_type="image/png")

  async def setup_retry(request):
    """Ask for another round of the sign-in; only the page served here may."""
    if request.headers.get("Origin") != f"http://{request.host}":
      raise web.HTTPForbidden()
    if request.content_type != "application/json":
      raise web.HTTPUnsupportedMediaType()
    try:
      values = await request.json()
    except ValueError:
      values = None
    if values != {}:
      return web.json_response({"status": "invalid_command"}, status=400)
    bridge.setup.retry()
    return web.Response(
      text=compact({"status": "ok", "setup": bridge.setup.view()}), content_type="application/json",
    )

  app[RUNNING] = running
  routes = [
    web.get("/", asset("index.html", "text/html")),
    web.get("/app.js", asset("app.js", "text/javascript")),
    web.get("/style.css", asset("style.css", "text/css")),
    web.get("/golos-text-cyrillic.woff2", asset("golos-text-cyrillic.woff2", "font/woff2")),
    web.get("/golos-text-latin.woff2", asset("golos-text-latin.woff2", "font/woff2")),
    web.get("/api/state", state),
    web.get("/api/recipes", dishes),
    web.post("/api/command", command),
    web.get("/metrics", scrape),
  ]
  if bridge.setup is not None:
    # The sign-in exists only while no cooker is configured.
    routes += [web.get("/api/setup/code", setup_code), web.post("/api/setup", setup_retry)]
  app.add_routes(routes)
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
