# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
import dataclasses
import json
from pathlib import Path

import pytest

from miocooker import profiles
from miocooker.config import Topics, load_config
from miocooker.cooker import cooker_from_config
from miocooker.sync import connect

TOKEN = "0123456789abcdef0123456789abcdef"
VALID = f"""
name = "Мультиварка"
[cooker]
ip = "192.0.2.10"
token = "{TOKEN}"
[mqtt]
host = "192.0.2.2"
"""


def write(tmp_path, body):
  path = tmp_path / "config.toml"
  path.write_text(body, encoding="utf-8")
  return path


def test_defaults(tmp_path):
  config = load_config(write(tmp_path, VALID))
  assert (config.cooker_ip, config.cooker_token) == ("192.0.2.10", TOKEN)
  assert (config.cooker_model, config.cooker_mac) == (None, None)
  assert (config.mqtt_host, config.mqtt_port, config.mqtt_tls) == ("192.0.2.2", 1883, False)
  assert (config.prefix, config.discovery_prefix) == ("", "homeassistant")
  assert (config.home_assistant, config.allow_raw) == (True, False)
  assert (config.sensor_slope, config.sensor_intercept) == (0.846, 2.86)
  assert config.bowl_litres == 3.0  # the recipes are written for a 3-litre bowl
  assert (config.poll_interval, config.idle_poll_interval, config.request_timeout, config.retries) == (
    10.0, 30.0, 5.0, 2,
  )
  assert (config.name, config.language) == ("Мультиварка", "ru")


def test_token_stays_out_of_the_repr(tmp_path):
  assert TOKEN not in repr(load_config(write(tmp_path, VALID)))


def test_the_sensor_band_for_a_water_temperature(tmp_path):
  config = load_config(write(tmp_path, VALID))
  # In a hold the bottom sensor reads below the water, further below the hotter the water.
  assert {water: config.hold_band(water) for water in range(35, 100, 5)} == {
    35: 32, 40: 37, 45: 41, 50: 45, 55: 49, 60: 54, 65: 58, 70: 62, 75: 66, 80: 71, 85: 75, 90: 79, 95: 83,
  }
  # The line comes from one night against a thermometer: water = 1.1824 × the sensor's mean − 4.37,
  # its mean 0.83 above the band it is kept at. Being a whole number, the band leaves up to 0.6 °C.
  for water in range(32, 98):
    assert abs(1.1824 * (config.hold_band(water) + 0.83) - 4.37 - water) < 0.6, water
  # The water a hold can keep is the sensor's own range through that line.
  assert config.water_targets == (32, 97)
  assert (config.hold_band(32), config.hold_band(97)) == profiles.HOLD_TARGETS
  assert (config.hold_band(31), config.hold_band(98)) == (29, 86)
  # Without the correction the water is the sensor; another line moves the range with it.
  assert dataclasses.replace(config, sensor_slope=1, sensor_intercept=0).water_targets == profiles.HOLD_TARGETS
  shifted = dataclasses.replace(config, sensor_slope=1, sensor_intercept=-3)
  assert (shifted.water_targets, shifted.hold_band(60)) == ((33, 88), 57)


def test_full_configuration(tmp_path):
  config = load_config(write(tmp_path, f"""
name = "Rice cooker"
language = "en"
poll_interval = 5
idle_poll_interval = 60
request_timeout = 8
retries = 0
allow_raw = true
[cooker]
ip = "192.0.2.10"
token = "{TOKEN.upper()}"
model = "chunmi.cooker.normal2"
mac = "40:31:3C:12:34:56"
sensor_slope = 1
sensor_intercept = 0
bowl_litres = 4
[mqtt]
host = "mqtt.example"
port = 8884
tls = true
topic_prefix = "kitchen"
discovery_prefix = "ha"
home_assistant = false
"""))
  assert config.cooker_token == TOKEN
  assert (config.cooker_model, config.cooker_mac, config.sensor_slope, config.sensor_intercept) == (
    "chunmi.cooker.normal2", "40313c123456", 1, 0,
  )
  assert (config.bowl_litres, type(config.bowl_litres)) == (4.0, float)
  assert (config.poll_interval, config.idle_poll_interval, config.request_timeout, config.retries) == (
    5, 60, 8, 0,
  )
  assert config.allow_raw is True
  assert (config.mqtt_host, config.mqtt_port, config.mqtt_tls) == ("mqtt.example", 8884, True)
  assert (config.prefix, config.discovery_prefix, config.home_assistant) == ("kitchen/", "ha", False)
  assert (config.name, config.language) == ("Rice cooker", "en")


def test_tls_switches_the_default_port(tmp_path):
  config = load_config(write(tmp_path, VALID.replace("host = ", "tls = true\nhost = ")))
  assert (config.mqtt_port, config.mqtt_tls) == (8883, True)


def test_environment_overrides(tmp_path, monkeypatch):
  monkeypatch.setenv("MIOCOOKER_COOKER_IP", "10.0.0.8")
  monkeypatch.setenv("MIOCOOKER_MQTT_HOST", "broker")
  monkeypatch.setenv("MIOCOOKER_MQTT_PORT", "1884")
  monkeypatch.setenv("MIOCOOKER_MQTT_TLS", "true")
  monkeypatch.setenv("MIOCOOKER_MQTT_USERNAME", "user")
  monkeypatch.setenv("MIOCOOKER_MQTT_PASSWORD", "secret")
  config = load_config(write(tmp_path, VALID))
  assert config.cooker_ip == "10.0.0.8"
  assert (config.mqtt_host, config.mqtt_port, config.mqtt_tls) == ("broker", 1884, True)
  assert (config.mqtt_username, config.mqtt_password) == ("user", "secret")
  assert "secret" not in repr(config)
  monkeypatch.setenv("MIOCOOKER_MQTT_PORT", "70000")
  with pytest.raises(ValueError):
    load_config(write(tmp_path, VALID))


def test_the_page_of_a_container_listens_on_every_address(tmp_path, monkeypatch):
  # Compose publishes the container's port; the page listens on all of the container's own
  # addresses, whatever address the configuration names, and the port is web.port.
  body = VALID.replace("[mqtt]", '[web]\nhost = "192.0.2.1"\nport = 81\n[mqtt]')
  config = load_config(write(tmp_path, body))
  assert (config.web_host, config.web_port) == ("192.0.2.1", 81)
  monkeypatch.setenv("MIOCOOKER_WEB_HOST", "0.0.0.0")
  config = load_config(write(tmp_path, body))
  assert (config.web_host, config.web_port) == ("0.0.0.0", 81)
  monkeypatch.setenv("MIOCOOKER_WEB_HOST", "cooker.local")
  with pytest.raises(ValueError, match="web.host must be an IP address"):
    load_config(write(tmp_path, body))


@pytest.mark.parametrize("replacement", [
  ('token = "' + TOKEN + '"', "token = \"abc\""),
  ('ip = "192.0.2.10"', 'ip = "cooker.local"'),
  ('ip = "192.0.2.10"', 'ip = "127.0.0.1"'),
  ('ip = "192.0.2.10"', 'ip = "192.0.2.10"\nmodel = "chunmi.cooker.eh1"'),
  ('ip = "192.0.2.10"', 'ip = "192.0.2.10"\nmac = "40:31:3C"'),
  ('ip = "192.0.2.10"', 'ip = "192.0.2.10"\nsensor_slope = 3'),
  ('ip = "192.0.2.10"', 'ip = "192.0.2.10"\nsensor_slope = 0'),
  ('ip = "192.0.2.10"', 'ip = "192.0.2.10"\nsensor_intercept = "3"'),
  ('ip = "192.0.2.10"', 'ip = "192.0.2.10"\nbowl_litres = 0'),
  ('ip = "192.0.2.10"', 'ip = "192.0.2.10"\nbowl_litres = 12'),
  ('ip = "192.0.2.10"', 'ip = "192.0.2.10"\nbowl_litres = "3"'),
  ('ip = "192.0.2.10"', 'ip = "192.0.2.10"\nsensor_intercept = true'),
  ('name = "Мультиварка"', 'name = "line\\nbreak"'),
  ('name = "Мультиварка"', 'name = "x"\nlanguage = "de"'),
  ('name = "Мультиварка"', 'name = "x"\npoll_interval = 1'),
  ('name = "Мультиварка"', 'name = "x"\nidle_poll_interval = 5'),
  ('name = "Мультиварка"', 'name = "x"\nretries = 2.5'),
  ('name = "Мультиварка"', 'name = "x"\nallow_raw = "yes"'),
  ('host = "192.0.2.2"', 'host = "192.0.2.2"\ntopic_prefix = "a/#"'),
  ('host = "192.0.2.2"', 'host = "192.0.2.2"\ndiscovery_prefix = ""'),
  ('host = "192.0.2.2"', 'host = "192.0.2.2"\nhome_assistant = 1'),
])
def test_invalid_values(tmp_path, replacement):
  with pytest.raises(ValueError):
    load_config(write(tmp_path, VALID.replace(*replacement)))


def test_missing_token_and_tables(tmp_path):
  with pytest.raises(ValueError):
    load_config(write(tmp_path, VALID.replace(f'token = "{TOKEN}"', "")))
  with pytest.raises(ValueError):
    load_config(write(tmp_path, 'name = "x"\ncooker = "nope"\n[mqtt]\n'))


def test_topics():
  topics = Topics("kitchen/cooker", "ha")
  assert topics.status == "kitchen/cooker/status"
  assert topics.reachable == "kitchen/cooker/reachable"
  assert topics.state == "kitchen/cooker/state"
  assert topics.command == "kitchen/cooker/command"
  assert topics.result == "kitchen/cooker/result"
  assert Topics("cooker").discovery_prefix == "homeassistant"


ACCOUNT_ONLY = """
[xiaomi]
credentials = "login.json"
devices = "devices.json"
[mqtt]
host = "192.0.2.2"
"""


def cooker(did="100000001", **changes):
  """A device store record as `miocooker login` writes it."""
  record = {
    "did": did, "name": "Рисоварка", "model": "chunmi.cooker.normal2", "region": "cn",
    "ip": "192.0.2.10", "mac": "aa:bb:cc:12:34:56", "token": TOKEN,
    "supported": True, "lan_verified": True,
  }
  record.update(changes)
  return record


def stored(tmp_path, cookers, body=ACCOUNT_ONLY):
  (tmp_path / "devices.json").write_text(
    json.dumps({"updated_at": "2026-12-03T12:00:00+03:00", "cookers": cookers}), encoding="utf-8",
  )
  return write(tmp_path, body)


def test_cooker_from_the_device_store(tmp_path):
  config = load_config(stored(tmp_path, [cooker()]))
  assert (config.cooker_ip, config.cooker_token) == ("192.0.2.10", TOKEN)
  assert (config.cooker_model, config.cooker_mac) == ("chunmi.cooker.normal2", "aabbcc123456")
  assert (config.xiaomi_credentials, config.xiaomi_devices) == (
    tmp_path / "login.json", tmp_path / "devices.json",
  )
  assert TOKEN not in repr(config)


def test_xiaomi_file_names(tmp_path):
  config = load_config(write(tmp_path, VALID.replace(
    "[mqtt]", '[xiaomi]\ncredentials = "account/sign-in.json"\ndevices = "/var/lib/miocooker/cookers.json"\n[mqtt]',
  )))
  assert config.xiaomi_credentials == tmp_path / "account" / "sign-in.json"
  assert config.xiaomi_devices == Path("/var/lib/miocooker/cookers.json")
  plain = load_config(write(tmp_path, VALID))
  assert (plain.xiaomi_credentials, plain.xiaomi_devices) == (tmp_path / "login.json", tmp_path / "devices.json")
  # The settings the page saves lie next to them by default, and wherever they are named to lie.
  assert plain.settings_path == tmp_path / "settings.json"
  assert load_config(write(tmp_path, 'settings_file = "state/gateway.json"\n' + VALID)).settings_path == (
    tmp_path / "state" / "gateway.json"
  )
  with pytest.raises(ValueError, match="Invalid path for settings_file"):
    load_config(write(tmp_path, 'settings_file = ""\n' + VALID))


def test_the_store_is_not_needed_when_address_and_token_are_set(tmp_path):
  config = load_config(stored(tmp_path, [cooker(ip="192.0.2.99", token="a" * 32)], VALID))
  assert (config.cooker_ip, config.cooker_token) == ("192.0.2.10", TOKEN)


def test_choosing_among_several_cookers(tmp_path):
  second = cooker("100000002", name="Вторая", ip="192.0.2.11", token="a" * 32)
  with pytest.raises(ValueError, match=(
    r"Several cookers are saved; choose one with cooker.did: "
    r"100000001 \(Рисоварка\), 100000002 \(Вторая\)"
  )):
    load_config(stored(tmp_path, [cooker(), second]))
  # An unsupported one does not count and does not have to be chosen.
  load_config(stored(tmp_path, [cooker(), cooker("100000003", model="chunmi.cooker.eh1", supported=False)]))
  chosen = ACCOUNT_ONLY.replace("[mqtt]", '[cooker]\ndid = "100000002"\n[mqtt]')
  config = load_config(stored(tmp_path, [cooker(), second], chosen))
  assert (config.cooker_ip, config.cooker_token) == ("192.0.2.11", "a" * 32)
  # The choice travels with the configuration: the page looks for that cooker alone.
  assert config.cooker_did == "100000002"
  assert load_config(stored(tmp_path, [cooker()])).cooker_did is None
  with pytest.raises(ValueError, match="No cooker with did 42 in the device store"):
    load_config(stored(tmp_path, [cooker()], ACCOUNT_ONLY.replace("[mqtt]", '[cooker]\ndid = "42"\n[mqtt]')))
  with pytest.raises(ValueError, match="cooker.did must be a device id"):
    load_config(stored(tmp_path, [cooker()], ACCOUNT_ONLY.replace("[mqtt]", '[cooker]\ndid = ""\n[mqtt]')))
  with pytest.raises(ValueError, match="Invalid path for xiaomi.devices"):
    load_config(stored(tmp_path, [cooker()], ACCOUNT_ONLY.replace('"devices.json"', "5")))
  with pytest.raises(ValueError, match="there is no device store"):
    load_config(write(tmp_path, ACCOUNT_ONLY.replace('"devices.json"', '"nowhere.json"').replace(
      "[mqtt]", '[cooker]\ndid = "100000001"\n[mqtt]',
    )))


def test_unusable_device_store(tmp_path):
  cases = [
    ("{", "not valid JSON"),
    ('{"cookers": "none"}', "not a device store"),
    (json.dumps({"cookers": ["nope"]}), "not a device store"),
    (json.dumps({"cookers": []}), "The device store has no usable cooker"),
    (json.dumps({"cookers": [cooker(model="chunmi.cooker.eh1", supported=False)]}),
     r"Рисоварка \(chunmi.cooker.eh1\) is not a supported cooker model"),
    (json.dumps({"cookers": [cooker(token="short")]}),
     "devices.json has no valid token for Рисоварка; run `miocooker login` again"),
  ]
  for store, message in cases:
    (tmp_path / "devices.json").write_text(store, encoding="utf-8")
    with pytest.raises(ValueError, match=message):
      load_config(write(tmp_path, ACCOUNT_ONLY))


def test_cooker_without_address_or_token(tmp_path):
  config = load_config(stored(tmp_path, [cooker(ip=None)]))
  assert (config.cooker_ip, config.cooker_token) == (None, TOKEN)
  with pytest.raises(ValueError, match="No cooker address"):
    cooker_from_config(config)
  config = load_config(stored(tmp_path, [cooker(token="")]))
  assert (config.cooker_ip, config.cooker_token) == ("192.0.2.10", None)
  with pytest.raises(ValueError, match="No cooker token"):
    cooker_from_config(config)


def test_without_any_cooker(tmp_path):
  # Only the Xiaomi account is configured: the bridge cannot start, `login` can.
  config = load_config(write(tmp_path, '[mqtt]\nhost = "192.0.2.2"\n'))
  assert (config.cooker_ip, config.cooker_token, config.cooker_model, config.cooker_mac) == (None,) * 4
  assert (config.xiaomi_credentials, config.xiaomi_devices) == (tmp_path / "login.json", tmp_path / "devices.json")
  with pytest.raises(ValueError, match="No cooker token: run `miocooker login`"):
    cooker_from_config(config)
  with pytest.raises(ValueError, match="Pass host and token"):
    connect()
  with pytest.raises(ValueError, match="No cooker token"):
    connect(config=tmp_path / "config.toml")


def test_connect_uses_the_store(tmp_path):
  client = connect(config=stored(tmp_path, [cooker()]))
  assert (client.host, client.token, client.model) == ("192.0.2.10", TOKEN, "chunmi.cooker.normal2")
  assert client.programs() == list(profiles.PROFILES["MODEL_NORMAL_GROUP1"])


def test_mac_with_dashes(tmp_path):
  config = load_config(write(tmp_path, VALID.replace(
    f'token = "{TOKEN}"', f'token = "{TOKEN}"\nmac = "AA-BB-CC-12-34-56"',
  )))
  assert config.cooker_mac == "aabbcc123456"


def test_xiaomi_table_validation(tmp_path):
  with pytest.raises(ValueError, match=r"Expected a \[xiaomi\] configuration table"):
    load_config(write(tmp_path, 'xiaomi = "nope"\n' + VALID))
  with pytest.raises(ValueError, match="Invalid path for xiaomi.credentials"):
    load_config(write(tmp_path, VALID + '[xiaomi]\ncredentials = ""\n'))
  with pytest.raises(ValueError, match="Invalid path for xiaomi.credentials"):
    load_config(write(tmp_path, VALID + '[xiaomi]\ncredentials = 5\n'))


def test_example_configuration(tmp_path):
  example = (Path(__file__).parent.parent / "config.example.toml").read_text(encoding="utf-8")
  # As shipped it carries the Xiaomi account only, ready for `miocooker login`.
  config = load_config(write(tmp_path, example))
  assert (config.cooker_ip, config.cooker_token, config.cooker_model) == (None, None, None)
  assert (config.xiaomi_credentials, config.xiaomi_devices) == (
    tmp_path / "login.json", tmp_path / "devices.json",
  )
  assert (config.mqtt_host, config.mqtt_port) == ("192.168.0.2", 1883)
  # The page is on, on every address: under Compose the published port decides who reaches it.
  assert (config.web_enabled, config.web_host, config.web_port) == (True, "0.0.0.0", 8098)
  # With the token lines uncommented it names the cooker directly.
  manual = "".join(
    line[2:] if line.startswith(("# ip = ", "# token = ")) else line for line in example.splitlines(keepends=True)
  )
  config = load_config(write(tmp_path, manual))
  assert (config.cooker_ip, config.cooker_token) == ("192.168.0.100", "0123456789abcdef0123456789abcdef")


def test_web_settings(tmp_path):
  # Every address by default: a container is reached through the port published for it.
  config = load_config(write(tmp_path, VALID))
  assert (config.web_enabled, config.web_host, config.web_port) == (True, "0.0.0.0", 8098)
  config = load_config(write(tmp_path, VALID.replace("[mqtt]", '[web]\nhost = "0.0.0.0"\nport = 80\n[mqtt]')))
  assert (config.web_enabled, config.web_host, config.web_port) == (True, "0.0.0.0", 80)
  config = load_config(write(tmp_path, VALID.replace("[mqtt]", '[web]\nhost = "::"\nenabled = false\n[mqtt]')))
  assert (config.web_enabled, config.web_host, config.web_port) == (False, "::", 8098)
  for body, message in (
      ('[web]\nhost = "cooker.local"\n[mqtt]', "web.host must be an IP address"),
      ('[web]\nport = 0\n[mqtt]', "web.port"),
      ('[web]\nport = 70000\n[mqtt]', "web.port"),
      ('[web]\nport = 8098.5\n[mqtt]', "web.port"),
      ('[web]\nenabled = "yes"\n[mqtt]', "web.enabled must be a boolean"),
  ):
    with pytest.raises(ValueError, match=message):
      load_config(write(tmp_path, VALID.replace("[mqtt]", body)))
  with pytest.raises(ValueError, match=r"Expected a \[web\] configuration table"):
    load_config(write(tmp_path, 'web = "x"\n' + VALID))
