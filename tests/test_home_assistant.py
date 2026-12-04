# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
import json

from miocooker import __version__, profiles
from miocooker.config import Topics
from miocooker.home_assistant import discovery
from miocooker.protocol import normalize_mac


def build(language="ru", **overrides):
  topics = Topics("home/cooker", "homeassistant")
  options = {
    "device_id": "miocooker_40313c123456", "name": "Мультиварка", "model": "chunmi.cooker.normal2",
    "hw_version": "V3", "sw_version": "2.1.3", "group": "MODEL_NORMAL_GROUP1", "language": language,
  }
  options.update(overrides)
  return discovery(topics, **options)


def unique_ids(values):
  return [len({json.dumps(component["unique_id"]) for component in value["components"].values()})
          for value in values]


def test_discovery_topic_and_device():
  topic, payload = build()
  assert topic == "homeassistant/device/miocooker_40313c123456/config"
  assert payload["device"] == {
    "identifiers": ["miocooker_40313c123456"], "name": "Мультиварка", "manufacturer": "Xiaomi",
    "model": "chunmi.cooker.normal2", "hw_version": "V3", "sw_version": "2.1.3",
  }
  assert payload["origin"] == {"name": "miocooker", "sw_version": __version__}
  assert payload["state_topic"] == "home/cooker/state"
  assert payload["qos"] == 1
  assert payload["availability_mode"] == "all"
  assert [entry["topic"] for entry in payload["availability"]] == [
    "home/cooker/status", "home/cooker/reachable",
  ]
  assert json.loads(json.dumps(payload, ensure_ascii=False)) == payload


def test_every_component_is_complete_and_unique():
  _, payload = build()
  components = payload["components"]
  ids = [component["unique_id"] for component in components.values()]
  assert len(ids) == len(set(ids))
  for key, component in components.items():
    assert component["unique_id"] == f"miocooker_40313c123456_{key}"
    assert component["platform"] in {"sensor", "binary_sensor", "button", "switch"}
    assert component["name"]
    if component["platform"] != "button":
      assert "value_template" in component


def test_the_switch_of_keeping_warm_afterwards():
  # One switch for the setting the gateway saves; on and off both reach it as the command that changes it.
  for language, name in (("ru", "Автоподогрев"), ("en", "Auto keep warm")):
    switch = build(language)[1]["components"]["auto_keep_warm"]
    assert (switch["platform"], switch["name"]) == ("switch", name)
    assert switch["command_topic"] == "home/cooker/command"
    assert json.loads(switch["payload_on"]) == {"action": "settings", "auto_keep_warm": True}
    assert json.loads(switch["payload_off"]) == {"action": "settings", "auto_keep_warm": False}
    assert switch["value_template"] == "{{ 'on' if value_json.auto_keep_warm else 'off' }}"
    assert switch["retain"] is False


def test_buttons_send_commands():
  _, payload = build()
  components = payload["components"]
  start = components["start_kuaizhu"]
  assert start["name"] == "Запустить: Рис (быстрый)"
  assert start["command_topic"] == "home/cooker/command"
  assert json.loads(start["payload_press"]) == {"action": "start", "profile": "kuaizhu"}
  assert start["retain"] is False
  assert json.loads(components["stop"]["payload_press"]) == {"action": "stop"}
  assert set(components) >= {
    "mode", "program", "stage", "temperature", "target", "remaining", "keep_warm_minutes", "duration",
    "started_at", "cooking", "keep_warm", "stop",
  } | {f"start_{program}" for program in profiles.PROFILES["MODEL_NORMAL_GROUP1"]}
  assert "start_quick_rice" not in components


def test_target_sensor_names_the_hold():
  _, payload = build("en")
  target = payload["components"]["target"]
  assert target["name"] == "Target"
  assert (target["value_template"], target["device_class"], target["unit_of_measurement"]) == (
    "{{ value_json.target }}", "temperature", "°C",
  )
  assert build("ru")[1]["components"]["target"]["name"] == "Цель"


def test_pressure_group_offers_quick_rice_and_english_names():
  _, payload = build("en", group="MODEL_PRESSURE")
  components = payload["components"]
  assert components["start_quick_rice"]["name"] == "Start: Quick rice"
  assert [components[key]["name"] for key in ("mode", "remaining", "keep_warm", "stop")] == [
    "Mode", "Time left", "Keep warm", "Stop",
  ]


def test_units_and_classes():
  _, payload = build()
  components = payload["components"]
  temperature = components["temperature"]
  assert (temperature["device_class"], temperature["unit_of_measurement"]) == ("temperature", "°C")
  assert components["remaining"]["value_template"] == "{{ value_json.remaining }}"
  assert components["keep_warm_minutes"]["unit_of_measurement"] == "min"
  assert components["started_at"]["device_class"] == "timestamp"
  assert components["cooking"]["value_template"] == "{{ 'on' if value_json.cooking else 'off' }}"
  assert (components["cooking"]["payload_on"], components["cooking"]["payload_off"]) == ("on", "off")


def test_unknown_model_and_versions_are_omitted():
  _, payload = build(model=None, hw_version=None, sw_version=None)
  assert payload["device"]["model"] == "chunmi.cooker"
  assert "hw_version" not in payload["device"] and "sw_version" not in payload["device"]


def test_normalize_mac():
  assert normalize_mac("40:31:3C:12:34:56") == "40313c123456"
  assert normalize_mac("40313C123456") == "40313c123456"
  assert normalize_mac("not a mac") is None
  # The Xiaomi cloud writes dashes.
  assert normalize_mac("AA-BB-CC-12-34-56") == "aabbcc123456"
  assert normalize_mac(None) is None
