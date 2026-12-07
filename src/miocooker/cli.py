# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""Command-line entry points for the cooker and the cooker-to-MQTT bridge."""

import argparse
import asyncio
import json
import logging
import os
import signal
import sys
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

import aiohttp

from . import __version__, profiles, settings
from .config import Config, load_config
from .cooker import cooker_from_config
from .protocol import MiioError, discover
from .state import read_status, state_payload
from .xiaomi import qr
from .xiaomi.errors import XiaomiError

LOG = logging.getLogger("miocooker")


def arguments(argv=None):
  parser = argparse.ArgumentParser(prog="miocooker")
  parser.add_argument("-c", "--config", type=Path, default=Path("config.toml"))
  parser.add_argument("-v", "--verbose", action="store_true", help="Debug logging")
  parser.add_argument("--version", action="version", version=__version__)
  commands = parser.add_subparsers(dest="command", required=True)
  commands.add_parser("status", help="Read the cooker state as JSON")
  commands.add_parser("info", help="Read model, firmware and MAC as JSON")
  commands.add_parser("programs", help="List the built-in programs as JSON")
  commands.add_parser("temp-history", help="Read the temperatures recorded while cooking")
  commands.add_parser("stop", help="Stop cooking")
  commands.add_parser("discover", help="List miIO devices on the local network; needs no config")
  login = commands.add_parser(
    "login", help="Sign in to Xiaomi Home by QR code and save the cooker tokens",
  )
  login.add_argument(
    "--qr-image", type=Path, help="Where to save the QR code; default login-qr.png next to login.json",
  )
  login.add_argument(
    "--qr-wait", type=float, default=qr.QR_WAIT, metavar="SECONDS",
    help="How long to keep replacing an expired QR code; default 300 seconds",
  )
  login.add_argument("--show-token", action="store_true", help="Print the tokens instead of masking them")
  commands.add_parser("mqtt", help="Run the MQTT bridge")
  start = commands.add_parser("start", help="Start a program by id or a raw hex profile")
  start.add_argument("program", metavar="PROGRAM")
  start.add_argument("--minutes", type=int, help="Another duration, within the program's range")
  start.add_argument("--delay", type=int, metavar="MINUTES", help="Start the program this many minutes from now")
  warmth = start.add_mutually_exclusive_group()
  warmth.add_argument(
    "--auto-keep-warm", dest="auto_keep_warm", action="store_true", default=None,
    help="Keep the dish warm after the program, whatever the saved setting says",
  )
  warmth.add_argument(
    "--no-auto-keep-warm", dest="auto_keep_warm", action="store_false",
    help="Do not keep the dish warm after the program, whatever the saved setting says",
  )
  hold = commands.add_parser(
    "hold", help="Keep the water at a temperature for some minutes (sous-vide); the cooker ends by itself",
  )
  hold.add_argument("--temperature", type=int, required=True, help="Water temperature in °C")
  hold.add_argument("--minutes", type=int, required=True, help="How long to keep it")
  raw = commands.add_parser("raw", help="Send any miIO command; needs allow_raw = true")
  raw.add_argument("method")
  raw.add_argument("params", nargs="?", default="[]", help="JSON list of parameters")
  return parser.parse_args(argv)


def emit(value) -> None:
  print(json.dumps(value, indent=2, ensure_ascii=False))


async def run(args, config: Config | None) -> bool:
  loop = asyncio.get_running_loop()
  task = asyncio.current_task()
  loop.add_signal_handler(signal.SIGTERM, task.cancel)
  try:
    if args.command == "discover":
      found = await discover()
      for address, (device_id, mac) in sorted(found.items()):
        print(address, device_id.hex(), mac.hex() if mac else "-", sep="\t")
      if not found:
        # A broadcast of a container in a Docker network does not reach the home network.
        print("No miIO device answered. The search is a broadcast, which leaves a container only "
              "in its host's own network: under Compose run `docker compose run --rm tools discover`, "
              "with docker add --network host.", file=sys.stderr)
      return True
    if args.command == "login":
      from .account import report, sign_in

      qr_image = args.qr_image or config.xiaomi_credentials.parent / "login-qr.png"
      async with aiohttp.ClientSession() as session:
        records = await sign_in(session, config, qr_image, qr_wait=args.qr_wait)
      for line in report(records, config.xiaomi_devices, show_token=args.show_token):
        print(line)
      if not records:
        raise ValueError("No chunmi.cooker device in this Xiaomi account")
      return True
    if args.command == "mqtt" and config.cooker_ip is None and config.web_enabled:
      # No cooker to serve yet: the page signs in to Xiaomi Home, and the gateway
      # starts again with the cooker it finds.
      from .service import Bridge

      return await Bridge(config, None).run()
    cooker = cooker_from_config(config)
    try:
      if args.command == "mqtt":
        from .service import Bridge

        return await Bridge(config, cooker).run()
      if args.command == "status":
        status, temperature = await read_status(cooker)
        state = state_payload(
          status, temperature=temperature, language=config.language, now=datetime.now().astimezone(),
        )
        state["raw"] = asdict(status)
        emit(state)
      elif args.command == "info":
        emit(await cooker.info())
      elif args.command == "programs":
        group = profiles.group_for_model(cooker.model)
        emit([
          {**vars(profiles.PROGRAMS[program]), **vars(profiles.profile_times(profiles.PROFILES[group][program]))}
          for program in profiles.PROFILES[group]
        ])
      elif args.command == "temp-history":
        emit(list(await cooker.temperature_history()))
      elif args.command == "start":
        if profiles.valid_profile_hex(args.program) and not config.allow_raw:
          raise ValueError("Starting a raw profile needs allow_raw = true")
        # Keeping warm afterwards: the flag when given, else the setting the page saves; where the program may.
        warmth = profiles.keep_warm_choice(
          profiles.named_profile(profiles.group_for_model(cooker.model), args.program), args.auto_keep_warm,
          settings.load(config.settings_path)["auto_keep_warm"],
        )
        started = await cooker.start(args.program, args.minutes, delay=args.delay, auto_keep_warm=warmth)
        LOG.info(
          "Started %s%s%s%s", args.program if started == args.program.lower() else started[:8] + "…",
          f" in {args.delay} minutes" if args.delay is not None else "",
          f" for {args.minutes} minutes" if args.minutes is not None else "",
          ", keeping warm afterwards" if warmth else ", without keeping warm afterwards" if warmth is False else "",
        )
      elif args.command == "stop":
        await cooker.stop()
        LOG.info("Cooking stopped")
      elif args.command == "hold":
        # The water is what is asked for; the sensor reads below it in a hold.
        low, high = config.water_targets
        if not low <= args.temperature <= high:
          raise ValueError(f"The water temperature must be from {low} to {high} °C")
        band = config.hold_band(args.temperature)
        await cooker.hold(band, args.minutes)
        LOG.info("Keeping the water at %s °C for %s minutes (bottom sensor %s °C)", args.temperature, args.minutes, band)
      elif args.command == "raw":
        if not config.allow_raw:
          raise ValueError("raw commands are disabled; set allow_raw = true")
        try:
          params = json.loads(args.params)
        except ValueError:
          raise ValueError("params must be a JSON list") from None
        if not isinstance(params, list):
          raise ValueError("params must be a JSON list")
        emit(await cooker.raw(args.method, params))
      return True
    finally:
      cooker.close()
  except asyncio.CancelledError:
    return True
  finally:
    loop.remove_signal_handler(signal.SIGTERM)


def main(argv=None) -> int:
  os.umask(0o077)
  args = arguments(argv)
  logging.basicConfig(
    level=logging.DEBUG if args.verbose else logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
  )
  try:
    config = None if args.command == "discover" else load_config(args.config)
    return 0 if asyncio.run(run(args, config)) else 1
  except (MiioError, XiaomiError) as exc:
    LOG.error("%s", exc)
  except (FileNotFoundError, PermissionError) as exc:
    LOG.error("%s opening the configuration", type(exc).__name__)
  except ValueError as exc:
    LOG.error("%s", exc)
  except OSError as exc:
    LOG.error("Operation failed (%s)", type(exc).__name__)
  return 1


if __name__ == "__main__":
  raise SystemExit(main())
