# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""Home Assistant device discovery for one cooker."""

import json

from . import __version__, profiles


def discovery(topics, *, device_id: str, name: str, model: str | None,
              hw_version: str | None, sw_version: str | None, group: str,
              language: str) -> tuple[str, dict]:
  def component(key, platform, title, **options):
    return {
      "platform": platform, "name": title, "unique_id": f"{device_id}_{key}", **options,
    }

  def sensor(key, title, template, **options):
    return component(key, "sensor", title, value_template=template, **options)

  def binary(key, title, flag, **options):
    return component(
      key, "binary_sensor", title, payload_on="on", payload_off="off",
      value_template="{{ 'on' if value_json." + flag + " else 'off' }}", **options,
    )

  def button(key, title, command, icon):
    return component(
      key, "button", title, icon=icon, command_topic=topics.command, qos=0, retain=False,
      payload_press=json.dumps(command, separators=(",", ":")),
    )

  ru = language == "ru"

  def title(russian, english):
    return russian if ru else english

  components = {
    "mode": sensor("mode", title("Режим", "Mode"), "{{ value_json.mode_label }}", icon="mdi:stove"),
    "program": sensor("program", title("Программа", "Program"), "{{ value_json.program_label }}", icon="mdi:rice"),
    "stage": sensor("stage", title("Стадия", "Stage"), "{{ value_json.stage_label }}", icon="mdi:stairs"),
    "temperature": sensor(
      "temperature", title("Температура", "Temperature"), "{{ value_json.temperature }}",
      device_class="temperature", unit_of_measurement="°C", state_class="measurement",
    ),
    "target": sensor(
      "target", title("Цель", "Target"), "{{ value_json.target }}",
      device_class="temperature", unit_of_measurement="°C",
    ),
    "remaining": sensor(
      "remaining", title("Осталось", "Time left"), "{{ value_json.remaining }}", device_class="duration",
      unit_of_measurement="min", state_class="measurement", icon="mdi:timer-sand",
    ),
    "keep_warm_minutes": sensor(
      "keep_warm_minutes", title("Подогрев длится", "Keeping warm for"), "{{ value_json.keep_warm_minutes }}",
      device_class="duration", unit_of_measurement="min", state_class="total_increasing",
      icon="mdi:pot-steam",
    ),
    "duration": sensor(
      "duration", title("Длительность", "Duration"), "{{ value_json.duration }}", device_class="duration",
      unit_of_measurement="min",
    ),
    "started_at": sensor(
      "started_at", title("Начало готовки", "Cooking started"), "{{ value_json.started_at }}",
      device_class="timestamp",
    ),
    "cooking": binary("cooking", title("Готовит", "Cooking"), "cooking", device_class="running"),
    "keep_warm": binary("keep_warm", title("Подогрев", "Keep warm"), "keep_warm", icon="mdi:pot-steam"),
    # The saved setting of keeping the dish warm afterwards, switched by the command that changes it.
    "auto_keep_warm": component(
      "auto_keep_warm", "switch", title("Автоподогрев", "Auto keep warm"),
      payload_on=json.dumps({"action": "settings", "auto_keep_warm": True}, separators=(",", ":")),
      payload_off=json.dumps({"action": "settings", "auto_keep_warm": False}, separators=(",", ":")),
      value_template="{{ 'on' if value_json.auto_keep_warm else 'off' }}",
      command_topic=topics.command, qos=0, retain=False, icon="mdi:pot-steam",
    ),
    "stop": button("stop", title("Остановить", "Stop"), {"action": "stop"}, "mdi:stop"),
  }
  for program_id in profiles.PROFILES[group]:
    program = profiles.PROGRAMS[program_id]
    components[f"start_{program_id}"] = button(
      f"start_{program_id}", f"{title('Запустить', 'Start')}: {program.name_ru if ru else program.name}",
      {"action": "start", "profile": program_id}, "mdi:play",
    )
  if profiles.holds(group):
    # The dishes that are a hold start the same way, with their own temperature and time.
    for recipe_id in (*profiles.HOLD_RECIPES, *profiles.CHAIN_RECIPES):
      program = profiles.PROGRAMS[recipe_id]
      components[f"start_{recipe_id}"] = button(
        f"start_{recipe_id}", f"{title('Запустить', 'Start')}: {program.name_ru if ru else program.name}",
        {"action": "start", "profile": recipe_id}, "mdi:play",
      )

  device = {
    "identifiers": [device_id], "name": name, "manufacturer": "Xiaomi",
    "model": model or "chunmi.cooker",
  }
  if hw_version:
    device["hw_version"] = hw_version
  if sw_version:
    device["sw_version"] = sw_version
  payload = {
    "device": device,
    "origin": {"name": "miocooker", "sw_version": __version__},
    "availability": [
      {"topic": topics.status, "value_template": "{{ value_json.status }}"},
      {"topic": topics.reachable},
    ],
    "availability_mode": "all",
    "state_topic": topics.state,
    "qos": 1,
    "components": components,
  }
  topic = f"{topics.discovery_prefix}/device/{device_id}/config"
  return topic, payload
