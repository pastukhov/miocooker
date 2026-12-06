# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""Start only the HTTP adapter; this entry point never creates a miIO client."""

import argparse
import fcntl
import getpass
import logging
import os
from contextlib import contextmanager
from pathlib import Path

from aiohttp import web

from .auth import hash_password
from .config import load_config
from .server import create_app


@contextmanager
def instance_lock(database):
  """One service process per durable journal, even on different listener ports."""
  database = database.resolve()
  database.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
  fd = os.open(str(database) + ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
  try:
    try:
      fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
      raise ValueError("An Alice adapter is already running with this database") from None
    yield
  finally:
    os.close(fd)


def main(argv=None):
  parser = argparse.ArgumentParser(prog="miocooker-alice")
  parser.add_argument("-c", "--config", type=Path, default=Path("alice.toml"))
  parser.add_argument("command", choices=("serve", "check-config", "hash-password"))
  args = parser.parse_args(argv)
  os.umask(0o077)
  try:
    if args.command == "hash-password":
      password = getpass.getpass("Owner password (at least 12 characters): ")
      if password != getpass.getpass("Repeat password: "):
        raise ValueError("Passwords do not match")
      print(hash_password(password))
      return 0
    config = load_config(args.config)
    if args.command == "check-config":
      print("Configuration valid. No network requests or cooker commands were sent.")
      return 0
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    with instance_lock(config.database):
      web.run_app(create_app(config), host=config.host, port=config.port, access_log=None, print=None,
                  shutdown_timeout=3)
    return 0
  except (ValueError, OSError) as error:
    parser.exit(2, f"Configuration error: {error}\n")


if __name__ == "__main__":
  raise SystemExit(main())
