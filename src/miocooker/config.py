# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""Load local configuration and resolve the cooker address and token."""

import ipaddress
import json
import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from . import profiles
from .protocol import MAC, normalize_mac

TOPIC = re.compile(r"[\w-]+(?:/[\w-]+)*")
TOKEN = re.compile(r"[0-9a-fA-F]{32}")
CREDENTIALS_FILE = "login.json"
DEVICES_FILE = "devices.json"
SETTINGS_FILE = "settings.json"
WEB_HOST = "0.0.0.0"
WEB_PORT = 8098
DID = re.compile(r"[\w.-]{1,64}")
NAME = re.compile(r"[^\x00-\x1f\x7f]{1,64}")
LANGUAGES = ("ru", "en")
# In a constant-temperature hold the bottom sensor reads below the water, and
# further below the hotter the water: the band it is kept at for a water
# temperature T is round(SENSOR_SLOPE * T + SENSOR_INTERCEPT). Measured against
# a thermometer on one cooker; see "Sous-vide" in the README.
SENSOR_SLOPE = 0.846
SENSOR_INTERCEPT = 2.86
# The recipes of the page are written for this bowl; their grams and millilitres
# follow its volume. The cooker does not say how big its bowl is, and one model
# comes with more than one, so it is set here.
BOWL_LITRES = 3.0


@dataclass(frozen=True)
class Topics:
  base: str
  discovery_prefix: str = "homeassistant"

  @property
  def status(self):
    return f"{self.base}/status"

  @property
  def reachable(self):
    return f"{self.base}/reachable"

  @property
  def state(self):
    return f"{self.base}/state"

  @property
  def command(self):
    return f"{self.base}/command"

  @property
  def result(self):
    return f"{self.base}/result"


@dataclass(frozen=True)
class Config:
  """Validated settings.

  `cooker_ip` and `cooker_token` stay None while no cooker is configured, so
  `miocooker login` can run before the first cooker is known. `cooker_did`
  names the cooker to serve when the account holds several.
  """
  cooker_ip: str | None
  cooker_token: str | None = field(repr=False)
  cooker_model: str | None
  cooker_mac: str | None
  name: str
  language: str
  cooker_did: str | None = None
  poll_interval: float = 10.0
  idle_poll_interval: float = 30.0
  request_timeout: float = 5.0
  retries: int = 2
  allow_raw: bool = False
  sensor_slope: float = SENSOR_SLOPE
  sensor_intercept: float = SENSOR_INTERCEPT
  bowl_litres: float = BOWL_LITRES
  mqtt_host: str = "localhost"
  mqtt_port: int = 1883
  mqtt_tls: bool = False
  mqtt_username: str | None = field(default=None, repr=False)
  mqtt_password: str | None = field(default=None, repr=False)
  prefix: str = ""
  home_assistant: bool = True
  discovery_prefix: str = "homeassistant"
  xiaomi_credentials: Path = Path(CREDENTIALS_FILE)
  xiaomi_devices: Path = Path(DEVICES_FILE)
  settings_path: Path = Path(SETTINGS_FILE)
  web_enabled: bool = True
  web_host: str = WEB_HOST
  web_port: int = WEB_PORT

  def hold_band(self, water: int) -> int:
    """The band the bottom sensor is kept at to hold the water at `water` °C."""
    return round(self.sensor_slope * water + self.sensor_intercept)

  @property
  def water_targets(self) -> tuple[int, int]:
    """The water temperatures a hold can keep: the sensor's own range through the correction."""
    low, high = profiles.HOLD_TARGETS
    kept = [
      water for water in range(int((low - self.sensor_intercept) / self.sensor_slope) - 3,
                               int((high - self.sensor_intercept) / self.sensor_slope) + 4)
      if low <= self.hold_band(water) <= high
    ]
    return kept[0], kept[-1]


def number(table: dict, key: str, default, low, high, *, integer=False, label: str | None = None):
  """A number from a table; `label` names the key in errors when the table is not obvious."""
  value = table.get(key, default)
  shown = label or key
  if integer and type(value) is not int:
    raise ValueError(f"Expected an integer for {shown}")
  if type(value) not in (int, float) or isinstance(value, bool) or not low <= value <= high:
    raise ValueError(f"Invalid configuration value for {shown}")
  return value


def flag(table: dict, key: str, default: bool, label: str | None = None) -> bool:
  value = table.get(key, default)
  if type(value) is not bool:
    raise ValueError(f"{label or key} must be a boolean")
  return value


def topic_prefix(value, label: str) -> str:
  if not isinstance(value, str) or not TOPIC.fullmatch(value):
    raise ValueError(f"Invalid MQTT topic prefix for {label}")
  return value


def local_path(value, key: str, base: Path) -> Path:
  """A configured file; a relative name counts from the configuration file."""
  if not isinstance(value, str) or not value or "\x00" in value:
    raise ValueError(f"Invalid path for {key}")
  return base / value


def load_devices(path: Path | None) -> dict | None:
  """The device store written by `miocooker login`, or None when there is none."""
  if path is None:
    return None
  try:
    store = json.loads(path.read_text(encoding="utf-8"))
  except FileNotFoundError:
    return None
  except ValueError:
    raise ValueError(f"{path.name} is not valid JSON; run `miocooker login` again") from None
  if not isinstance(store, dict) or not isinstance(store.get("cookers"), list) or any(
      not isinstance(record, dict) for record in store["cookers"]
  ):
    raise ValueError(f"{path.name} is not a device store; run `miocooker login` again")
  return store


def select_cooker(store: dict | None, did: str | None) -> dict | None:
  """The cooker to use from the device store, told apart by `did` when there are several.

  None when there is no store at all: the configuration then carries the
  Xiaomi account only, which is enough for `miocooker login`.
  """
  if store is None:
    if did is not None:
      raise ValueError("cooker.did is set, but there is no device store; run `miocooker login`")
    return None
  cookers = store["cookers"]
  if did is not None:
    cookers = [record for record in cookers if record.get("did") == did]
    if not cookers:
      raise ValueError(f"No cooker with did {did} in the device store")
  usable = [record for record in cookers if record.get("supported", True)]
  if not usable:
    if cookers:
      raise ValueError(
        f"{cookers[0].get('name') or 'The saved cooker'} ({cookers[0].get('model')}) "
        "is not a supported cooker model"
      )
    raise ValueError("The device store has no usable cooker; run `miocooker login` again")
  if len(usable) > 1:
    listed = ", ".join(f"{record.get('did')} ({record.get('name')})" for record in usable)
    raise ValueError(f"Several cookers are saved; choose one with cooker.did: {listed}")
  return usable[0]


def cooker_connection(cooker: dict, devices: Path | None) -> dict:
  """Resolve the address and token from [cooker], the environment or the device store."""
  ip = os.environ.get("MIOCOOKER_COOKER_IP", cooker.get("ip"))
  token = os.environ.get("MIOCOOKER_COOKER_TOKEN", cooker.get("token"))
  if (ip is None) != (token is None):
    raise ValueError("Configure both cooker.ip and cooker.token, or neither")
  did = cooker.get("did")
  if did is not None and (not isinstance(did, str) or not DID.fullmatch(did)):
    raise ValueError("cooker.did must be a device id listed by `miocooker login`")
  model, mac = cooker.get("model"), cooker.get("mac")
  saved = select_cooker(load_devices(devices), did) if ip is None else None
  if saved is not None:
    ip, token = saved.get("ip"), saved.get("token") or None
    model, mac = model or saved.get("model"), mac or saved.get("mac")
  address = None
  if ip is not None:
    try:
      address = ipaddress.IPv4Address(ip)
    except ValueError:
      raise ValueError("cooker.ip must be an IPv4 address") from None
    if (address.is_unspecified or address.is_multicast or address.is_loopback
        or address.is_reserved or int(address) == 0xFFFFFFFF):
      raise ValueError("Invalid cooker.ip address")
  if token is not None and (not isinstance(token, str) or not TOKEN.fullmatch(token)):
    if saved is None:
      raise ValueError("cooker.token must be 32 hexadecimal characters")
    raise ValueError(
      f"{devices.name} has no valid token for {saved.get('name') or 'the cooker'}; "
      "run `miocooker login` again"
    )
  if model is not None and model not in profiles.SUPPORTED_MODELS:
    raise ValueError(f"cooker.model must be one of: {', '.join(profiles.SUPPORTED_MODELS)}")
  if mac is not None and (not isinstance(mac, str) or not MAC.fullmatch(mac)):
    raise ValueError("cooker.mac must be a MAC address")
  return {
    "cooker_ip": str(address) if address else None,
    "cooker_token": token.lower() if token else None,
    "cooker_did": did,
    "cooker_model": model,
    "cooker_mac": normalize_mac(mac),
    "sensor_slope": number(cooker, "sensor_slope", SENSOR_SLOPE, 0.5, 1.5, label="cooker.sensor_slope"),
    "sensor_intercept": number(
      cooker, "sensor_intercept", SENSOR_INTERCEPT, -20, 20, label="cooker.sensor_intercept"
    ),
    "bowl_litres": float(number(cooker, "bowl_litres", BOWL_LITRES, 1, 10, label="cooker.bowl_litres")),
  }


def mqtt_connection(mqtt: dict) -> dict:
  prefix = mqtt.get("topic_prefix", "")
  discovery = topic_prefix(mqtt.get("discovery_prefix", "homeassistant"), "mqtt.discovery_prefix")
  host = os.environ.get("MIOCOOKER_MQTT_HOST", mqtt.get("host", "localhost"))
  tls = flag(mqtt, "tls", False)
  if "MIOCOOKER_MQTT_TLS" in os.environ:
    tls = {"true": True, "1": True, "false": False, "0": False}.get(os.environ["MIOCOOKER_MQTT_TLS"].lower())
  if not isinstance(host, str) or not host or any(c.isspace() for c in host) or type(tls) is not bool:
    raise ValueError("Invalid MQTT host or TLS setting")
  if "MIOCOOKER_MQTT_PORT" in os.environ:
    raw = os.environ["MIOCOOKER_MQTT_PORT"]
    if not re.fullmatch(r"[0-9]{1,5}", raw):
      raise ValueError("Invalid MIOCOOKER_MQTT_PORT")
    mqtt = {**mqtt, "port": int(raw)}
  return {
    "mqtt_host": host,
    "mqtt_port": number(mqtt, "port", 8883 if tls else 1883, 1, 65535, integer=True),
    "mqtt_tls": tls,
    "mqtt_username": os.environ.get("MIOCOOKER_MQTT_USERNAME"),
    "mqtt_password": os.environ.get("MIOCOOKER_MQTT_PASSWORD"),
    "prefix": f"{topic_prefix(prefix, 'mqtt.topic_prefix')}/" if prefix else "",
    "discovery_prefix": discovery,
  }


def web_settings(web: dict) -> dict:
  """The web interface: on by default, on every address of the machine it runs on.

  Under Compose the port published for the container decides who reaches the
  page; the environment names every address of the container, whatever address
  the configuration gives.
  """
  host = os.environ.get("MIOCOOKER_WEB_HOST") or web.get("host", WEB_HOST)
  if host != "localhost":
    try:
      ipaddress.ip_address(host)
    except ValueError:
      raise ValueError("web.host must be an IP address, for example 0.0.0.0") from None
  return {
    "web_enabled": flag(web, "enabled", True, "web.enabled"),
    "web_host": host,
    "web_port": number(web, "port", WEB_PORT, 1, 65535, integer=True, label="web.port"),
  }


def table(data: dict, name: str) -> dict:
  value = data.get(name, {})
  if not isinstance(value, dict):
    raise ValueError(f"Expected a [{name}] configuration table")
  return value


def load_config(path: Path) -> Config:
  with path.open("rb") as stream:
    data = tomllib.load(stream)
  cooker, mqtt, xiaomi, web = (
    table(data, "cooker"), table(data, "mqtt"), table(data, "xiaomi"), table(data, "web"),
  )
  name = data.get("name", "Мультиварка")
  if not isinstance(name, str) or not NAME.fullmatch(name):
    raise ValueError("Invalid device name")
  language = data.get("language", "ru")
  if language not in LANGUAGES:
    raise ValueError(f"language must be one of: {', '.join(LANGUAGES)}")
  poll = number(data, "poll_interval", 10.0, 2, 3600)
  idle = number(data, "idle_poll_interval", 30.0, poll, 3600)
  timeout = number(data, "request_timeout", 5.0, 1, 30)
  base = path.resolve().parent
  devices = local_path(xiaomi.get("devices", DEVICES_FILE), "xiaomi.devices", base)
  return Config(
    **cooker_connection(cooker, devices), name=name, language=language,
    poll_interval=poll, idle_poll_interval=idle, request_timeout=timeout,
    retries=number(data, "retries", 2, 0, 5, integer=True),
    allow_raw=flag(data, "allow_raw", False),
    **mqtt_connection(mqtt),
    home_assistant=flag(mqtt, "home_assistant", True),
    xiaomi_credentials=local_path(xiaomi.get("credentials", CREDENTIALS_FILE), "xiaomi.credentials", base),
    xiaomi_devices=devices,
    settings_path=local_path(data.get("settings_file", SETTINGS_FILE), "settings_file", base),
    **web_settings(web),
  )
