# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""Configuration of the separately exposed, single-owner Alice adapter."""

import ipaddress
import math
import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

from ..profiles import CHAIN_RECIPES, HOLD_RECIPES, MANUAL_RECIPES, PROGRAMS

DEFAULT_PROGRAMS = {
  "cereals": "jingzhu", "milk_porridge": "zhuzhou", "baking": "cake",
  "express": "kuaizhu", "one": "refan", "two": "sweet_rice", "vacuum": "hold",
  "steam": "steam", "boiling": "boiling", "baby_food": "baby_food", "macaroni": "macaroni", "pasta": "pasta",
  "pizza": "pizza", "yogurt": "yoghurt", "soup": "cooking", "preheat": "baowen",
  # Dishes that are a hold at one temperature, and the multicooker: a hold with the temperature and time set.
  "stewing": "stewing", "slow_cook": "slow_cook", "aspic": "aspic", "fowl": "fowl", "sauce": "sauce",
  "cheesecake": "cheesecake", "dessert": "dessert", "multicooker": "multicooker",
  # Recipes in steps: the gateway starts the second step when the first has run.
  "bread": "bread", "pilaf": "pilaf",
}
YANDEX_PROGRAMS = frozenset({
  "vacuum", "boiling", "baking", "dessert", "baby_food", "fowl", "frying", "yogurt",
  "cereals", "macaroni", "milk_porridge", "multicooker", "steam", "pasta", "pizza",
  "pilaf", "sauce", "soup", "stewing", "slow_cook", "deep_fryer", "bread", "aspic",
  "cheesecake", "preheat", "auto", "express", "one", "two", "three", "four", "five",
  "six", "seven", "eight", "nine", "ten",
})
IDENTIFIER = re.compile(r"[A-Za-z0-9_.-]{1,128}\Z")
# A gateway named by a host name, such as the Compose service it runs as.
HOSTNAME = re.compile(r"[A-Za-z0-9_](?:[A-Za-z0-9_.-]{0,251}[A-Za-z0-9_])?\Z")
METRICS_TOKEN = "MIOCOOKER_ALICE_METRICS_TOKEN"
# A router may terminate public HTTPS and proxy HTTP to one LAN interface.
# Use explicit RFC1918/ULA ranges: is_private also includes non-LAN addresses.
LAN_NETWORKS = tuple(ipaddress.ip_network(value) for value in (
  "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7",
))


def on_lan(address) -> bool:
  """A loopback or private address: where the unauthenticated gateway may be."""
  return address.is_loopback or any(address in network for network in LAN_NETWORKS)


@dataclass(frozen=True)
class AliceConfig:
  public_url: str
  client_id: str
  client_secret: str = field(repr=False)
  username: str
  password_hash: str = field(repr=False)
  skill_id: str
  callback_token: str = field(repr=False)
  database: Path
  user_id: str = "miocooker-owner"
  device_id: str = "miocooker-01"
  name: str = "Мультиварка"
  host: str = "0.0.0.0"  # every address: in a container, the published port decides who reaches it
  port: int = 8099
  bridge_url: str = "http://127.0.0.1:8098"
  metrics_token: str = field(default="", repr=False)  # empty: no numbers are served
  bridge_timeout: float = 1.0
  action_timeout: float = 2.0
  state_max_age: float = 45.0
  poll_interval: float = 2.0
  selection_ttl: float = 300.0
  allow_start: bool = False
  programs: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_PROGRAMS))


def _origin(value, scheme: str) -> str:
  if not isinstance(value, str):
    raise ValueError("An endpoint must be an origin URL")
  parts = urlsplit(value)
  try:
    port = parts.port
  except ValueError:
    raise ValueError("Invalid endpoint port") from None
  if (parts.scheme != scheme or not parts.hostname or parts.username is not None
      or parts.password is not None or parts.path not in ("", "/") or parts.query or parts.fragment
      or any(ord(char) < 33 for char in value) or (port is not None and not 1 <= port <= 65535)):
    raise ValueError(f"Endpoint must be a {scheme} origin without credentials, path or query")
  return value.rstrip("/")


def _number(value, low, high, name):
  if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
    raise ValueError(f"{name} must be between {low} and {high}")
  return float(value)


def load_config(path: Path, *, environ=None) -> AliceConfig:
  env = os.environ if environ is None else environ
  with Path(path).open("rb") as stream:
    data = tomllib.load(stream)
  oauth, callbacks, metrics = data.get("oauth", {}), data.get("callbacks", {}), data.get("metrics", {})
  bridge, listen = data.get("bridge", {}), data.get("listen", {})
  for section in (oauth, callbacks, bridge, listen, metrics):
    if not isinstance(section, dict):
      raise ValueError("Configuration sections must be tables")

  def secret(section, key, default):
    name = section.get(key, default)
    value = env.get(name) if isinstance(name, str) else None
    if not isinstance(value, str) or not value.strip() or any(ord(c) < 32 for c in value):
      raise ValueError(f"Set the secret environment variable for {key}")
    return value

  public_url = _origin(data.get("public_url"), "https")
  bridge_url = _origin(bridge.get("url", "http://127.0.0.1:8098"), "http")
  try:
    address = ipaddress.ip_address(urlsplit(bridge_url).hostname)
  except ValueError:
    # A name, such as the gateway's Compose service. It is resolved for each
    # request and has to answer with a loopback or private address.
    if not HOSTNAME.fullmatch(urlsplit(bridge_url).hostname or ""):
      raise ValueError("bridge.url must name the gateway by an IP address or a host name") from None
  else:
    if not on_lan(address):
      raise ValueError("The unauthenticated bridge must be on loopback or a private network")
  host = listen.get("host", "0.0.0.0")
  if not isinstance(host, str) or "%" in host:
    raise ValueError("Expected an unscoped literal listener IP")
  try:
    bind_address = ipaddress.ip_address(host)
  except ValueError:
    raise ValueError("listen.host must be a literal IP address") from None
  if not (on_lan(bind_address) or bind_address.is_unspecified):
    raise ValueError(
      "Listen on loopback, on 0.0.0.0 (what a container with a published port needs) "
      "or on an explicit private LAN IP behind an HTTPS reverse proxy"
    )
  port = listen.get("port", 8099)
  if type(port) is not int or not 1 <= port <= 65535:
    raise ValueError("listen.port must be a valid TCP port")
  # The numbers are read by whoever knows the token; without one there is no route at all.
  name = metrics.get("token_env", METRICS_TOKEN)
  if not isinstance(name, str) or not name:
    raise ValueError("metrics.token_env must name an environment variable")
  metrics_token = (env.get(name) or "").strip()
  if metrics_token and (not 16 <= len(metrics_token) <= 256
                        or any(not 33 <= ord(c) <= 126 for c in metrics_token)):
    raise ValueError("The metrics token must be 16 to 256 characters without spaces")
  programs = data.get("programs", DEFAULT_PROGRAMS)
  if (not isinstance(programs, dict) or not programs
      or any(k not in YANDEX_PROGRAMS or not isinstance(v, str) or (v not in PROGRAMS and v != "hold")
             or (v == "hold") != (k == "vacuum")
             # The multicooker is its own mode; a hold recipe keeps its name, or is the vacuum.
             or (v in MANUAL_RECIPES and k != v) or (v in HOLD_RECIPES and k not in (v, "vacuum"))
             or (v in CHAIN_RECIPES and k != v)
             for k, v in programs.items())
      or len(set(programs.values())) != len(programs)):
    raise ValueError("programs must map distinct Yandex modes to distinct built-in cooker programs")
  allow_start = data.get("allow_start", False)
  if type(allow_start) is not bool:
    raise ValueError("allow_start must be a boolean")
  client_id, username = oauth.get("client_id"), oauth.get("username")
  user_id, device_id = data.get("user_id", "miocooker-owner"), data.get("device_id", "miocooker-01")
  for name, value in (("client_id", client_id), ("username", username), ("user_id", user_id), ("device_id", device_id)):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
      raise ValueError(f"Invalid {name}")
  skill_id = callbacks.get("skill_id")
  if not isinstance(skill_id, str) or not re.fullmatch(r"[a-fA-F0-9-]{36}", skill_id):
    raise ValueError("callbacks.skill_id must be the UUID from the Dialogs console")
  try:
    skill_id = str(UUID(skill_id))
  except ValueError:
    raise ValueError("callbacks.skill_id must be the UUID from the Dialogs console") from None
  name = data.get("name", "Мультиварка")
  if not isinstance(name, str) or not 1 <= len(name) <= 64 or any(ord(c) < 32 for c in name):
    raise ValueError("Invalid device name")
  client_secret = secret(oauth, "client_secret_env", "MIOCOOKER_ALICE_CLIENT_SECRET")
  if len(client_secret) < 32:
    raise ValueError("OAuth client secret must contain at least 32 characters")
  password_hash = secret(oauth, "password_hash_env", "MIOCOOKER_ALICE_PASSWORD_HASH")
  if not re.fullmatch(r"pbkdf2_sha256\$600000\$[A-Za-z0-9_-]{22}\$[A-Za-z0-9_-]{43}", password_hash):
    raise ValueError("Generate the owner password hash with miocooker-alice hash-password")
  database = Path(data.get("database", "alice.sqlite3"))
  if not database.is_absolute():
    database = Path(path).resolve().parent / database
  return AliceConfig(
    public_url=public_url, client_id=client_id, client_secret=client_secret, username=username,
    password_hash=password_hash, skill_id=skill_id,
    callback_token=secret(callbacks, "token_env", "MIOCOOKER_ALICE_CALLBACK_TOKEN"), database=database,
    user_id=user_id, device_id=device_id, name=name, host=host, port=port, metrics_token=metrics_token,
    bridge_url=bridge_url, programs=dict(sorted(programs.items())), allow_start=allow_start,
    bridge_timeout=_number(bridge.get("timeout", 1.0), 0.1, 1.0, "bridge.timeout"),
    state_max_age=_number(bridge.get("state_max_age", 45.0), 2, 120, "bridge.state_max_age"),
    poll_interval=_number(callbacks.get("poll_interval", 2.0), 0.5, 5, "callbacks.poll_interval"),
  )
