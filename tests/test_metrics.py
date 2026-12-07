# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""The text a scrape reads, and what each set of numbers makes of what it is told."""

import re
from types import SimpleNamespace

import pytest

from miocooker import metrics
from miocooker.alice.adapter import Journal, answer

LINE = re.compile(r"^(?P<name>\w+)(?:\{(?P<labels>.*)\})? (?P<value>\S+)$")
ON = "devices.capabilities.on_off"
MODE = "devices.capabilities.mode"
RANGE = "devices.capabilities.range"


def read(text: str) -> dict:
  """The samples of a page, by metric and by its labels."""
  samples = {}
  for line in text.splitlines():
    if line.startswith("#"):
      continue
    found = LINE.match(line)
    assert found, line
    labels = re.findall(r'(\w+)="((?:[^"\\]|\\.)*)"', found["labels"] or "")
    samples[found["name"], frozenset(labels)] = float(found["value"])
  return samples


def sample(samples: dict, name: str, **labels) -> float:
  """The one sample of `name` whose labels carry the given ones."""
  found = [value for (metric, carried), value in samples.items() if metric == name and labels.items() <= carried]
  assert len(found) == 1, (name, labels, found)
  return found[0]


def cap(kind=ON, value=True):
  return {"type": kind, "state": {"instance": "on" if kind == ON else "program", "value": value}}


def state(**values):
  """A state as the bridge publishes it, idle unless told otherwise."""
  return {"mode": "waiting", "program": None, "cooking": False, "keep_warm": False, "finished": False,
          "temperature": 22, "target": None, "remaining": None, "keep_warm_minutes": None,
          "updated_at": "2026-12-07T12:00:00+03:00", **values}


def test_the_text_a_scrape_reads():
  registry = metrics.Registry()
  polls = registry.counter("example_polls_total", "Asks, by result.", ["result"])
  heat = registry.gauge("example_temperature", "How hot it is.")
  waits = registry.histogram("example_wait_seconds", "How long it took.", (.1, 1.0), ["route"])
  polls.add(result="ok")
  polls.add(3, result="ok")
  polls.add(result="failed")
  heat.set(61)
  waits.observe(.25, route="a")
  waits.observe(2, route="a")
  waits.observe(.5, route="b")
  assert registry.render() == (
    "# HELP example_polls_total Asks, by result.\n"
    "# TYPE example_polls_total counter\n"
    'example_polls_total{result="failed"} 1\n'
    'example_polls_total{result="ok"} 4\n'
    "# HELP example_temperature How hot it is.\n"
    "# TYPE example_temperature gauge\n"
    "example_temperature 61\n"
    "# HELP example_wait_seconds How long it took.\n"
    "# TYPE example_wait_seconds histogram\n"
    'example_wait_seconds_bucket{route="a",le="0.1"} 0\n'
    'example_wait_seconds_bucket{route="a",le="1.0"} 1\n'
    'example_wait_seconds_bucket{route="a",le="+Inf"} 2\n'
    'example_wait_seconds_sum{route="a"} 2.25\n'
    'example_wait_seconds_count{route="a"} 2\n'
    'example_wait_seconds_bucket{route="b",le="0.1"} 0\n'
    'example_wait_seconds_bucket{route="b",le="1.0"} 1\n'
    'example_wait_seconds_bucket{route="b",le="+Inf"} 1\n'
    'example_wait_seconds_sum{route="b"} 0.5\n'
    'example_wait_seconds_count{route="b"} 1\n'
  )


def test_labels_come_sorted_and_escaped_and_only_as_declared():
  registry = metrics.Registry()
  things = registry.counter("example_things_total", 'What it is: a "thing".', ["name", "kind"])
  things.add(kind="a\\b", name='c"d')
  assert registry.render() == (
    '# HELP example_things_total What it is: a "thing".\n'
    "# TYPE example_things_total counter\n"
    'example_things_total{kind="a\\\\b",name="c\\"d"} 1\n'
  )
  with pytest.raises(ValueError):
    things.add(kind="a")  # a label left out
  with pytest.raises(ValueError):
    things.add(kind="a", name="b", extra="c")  # a label nobody declared


def test_a_gauge_keeps_one_line_and_none_takes_it_away():
  registry = metrics.Registry()
  program = registry.gauge("example_program_info", "The program.", ["program"])
  heat = registry.gauge("example_temperature", "How hot it is.")
  heat.set(None)
  program.set(1, program="cake")
  program.set(1, program="jingzhu")  # another program: the old line goes, not a second one
  heat.set(float("inf"))
  assert read(registry.render()) == {
    ("example_program_info", frozenset({("program", "jingzhu")})): 1.0,
    ("example_temperature", frozenset()): float("inf"),
  }
  assert "example_temperature +Inf" in registry.render()
  program.set(None, program="jingzhu")
  assert all(metric != "example_program_info" for metric, _ in read(registry.render()))


def test_what_a_histogram_keeps_of_what_is_past_its_bounds():
  registry = metrics.Registry()
  waits = registry.histogram("example_wait_seconds", "How long.", (1.0,))
  waits.observe(5)
  waits.observe(-1)  # a clock that went backwards counts as no time at all
  samples = read(registry.render())
  assert sample(samples, "example_wait_seconds_bucket", le="1.0") == 1.0
  assert sample(samples, "example_wait_seconds_bucket", le="+Inf") == 2.0
  assert (sample(samples, "example_wait_seconds_sum"), sample(samples, "example_wait_seconds_count")) == (5.0, 2.0)


def test_the_fresheners_run_before_each_reading():
  registry = metrics.Registry()
  heat = registry.gauge("example_temperature", "How hot it is.")
  readings = iter([12, 14])
  registry.freshen(lambda: heat.set(next(readings)))
  assert read(registry.render())[("example_temperature", frozenset())] == 12.0
  assert read(registry.render())[("example_temperature", frozenset())] == 14.0


@pytest.mark.parametrize("component, made", [("gateway", metrics.Gateway), ("alice", metrics.Alice)])
def test_both_services_name_their_numbers_alike(component, made):
  text = made().registry.render()
  samples = read(text)
  names = [line.split("{")[0].split(" ")[0] for line in text.splitlines() if not line.startswith("#")]
  declared = [line.split()[2] for line in text.splitlines() if line.startswith("# TYPE")]
  counters = {line.split()[2] for line in text.splitlines() if line.endswith(" counter")}
  assert len(names) == len(set(names))
  assert all(re.fullmatch(r"[a-z_]+", name) for name in names)
  assert all(name.endswith("_total") for name in counters)
  for line in text.splitlines():
    if line.startswith("#") or "{" not in line:
      continue
    labels = re.findall(r'(\w+)="', line.split("{")[1])
    assert labels == sorted(labels), line
  assert sample(samples, "miocooker_build_info", component=component, version="0.1.0") == 1.0
  assert sample(samples, "process_start_time_seconds") > 1_700_000_000
  assert sample(samples, "process_resident_memory_bytes") > 0
  if component == "gateway":
    assert {"miocooker_state", "miocooker_programs_started_total", "miocooker_mqtt_publications_total"} <= set(declared)
    assert "miocooker_state" not in names  # nothing is known of the cooker before the first poll
  else:
    assert {"miocooker_alice_actions_total", "miocooker_alice_linked", "miocooker_alice_journal_rows"} <= set(declared)


def test_the_cooking_from_state_to_state():
  measured = metrics.Gateway()
  measured.cooked(None, state())
  samples = read(measured.registry.render())
  assert sample(samples, "miocooker_state") == 0.0
  assert sample(samples, "miocooker_temperature_celsius") == 22.0
  assert all(metric != "miocooker_program_info" for metric, _ in samples)
  # Half an hour of rice that ends in keeping the dish warm: cooked and completed.
  measured.cooked(state(), state(mode="running", program="jingzhu", cooking=True, remaining=50, temperature=30,
                                updated_at="2026-12-07T12:30:00+03:00"))
  samples = read(measured.registry.render())
  assert sample(samples, "miocooker_state") == 2.0
  assert sample(samples, "miocooker_remaining_minutes") == 50.0
  assert all(metric != "miocooker_target_temperature_celsius" for metric, _ in samples)  # rice is no hold
  measured.cooked(
    state(mode="running", program="jingzhu", cooking=True, remaining=50, updated_at="2026-12-07T12:30:00+03:00"),
    state(mode="autokeepwarm", program="jingzhu", keep_warm=True, keep_warm_minutes=114,
          updated_at="2026-12-07T13:00:00+03:00"))
  samples = read(measured.registry.render())
  assert sample(samples, "miocooker_state") == 3.0
  assert sample(samples, "miocooker_keep_warm_minutes") == 114.0
  assert sample(samples, "miocooker_cooking_seconds_total", program="jingzhu") == 1800.0
  assert sample(samples, "miocooker_program_ends_total", outcome="completed", program="jingzhu") == 1.0
  # Five minutes of cake that is stopped, and ten of a pilaf swapped for rice while it cooks.
  measured.cooked(state(mode="running", program="cake", cooking=True, updated_at="2026-12-07T14:00:00+03:00"),
                  state(mode="waiting", program="cake", updated_at="2026-12-07T14:05:00+03:00"))
  # ...and ten minutes of a pilaf, a hold at 96 °C, swapped for rice while it cooks.
  pilaf = state(mode="running", program="pilaf", cooking=True, target=96, updated_at="2026-12-07T15:00:00+03:00")
  measured.cooked(state(updated_at="2026-12-07T14:10:00+03:00"), pilaf)
  assert sample(read(measured.registry.render()), "miocooker_target_temperature_celsius") == 96.0
  measured.cooked(pilaf, state(mode="running", program="jingzhu", cooking=True, updated_at="2026-12-07T15:10:00+03:00"))
  samples = read(measured.registry.render())
  assert sample(samples, "miocooker_program_ends_total", outcome="cancelled", program="cake") == 1.0
  assert sample(samples, "miocooker_program_ends_total", outcome="cancelled", program="pilaf") == 1.0
  assert sample(samples, "miocooker_cooking_seconds_total", program="cake") == 300.0
  assert sample(samples, "miocooker_cooking_seconds_total", program="pilaf") == 600.0
  # A start that is scheduled is neither cooking nor idle, though the state says cooking.
  measured.cooked(state(), state(mode="precook", program="cake", cooking=True, updated_at="2026-12-07T16:00:00+03:00"))
  assert sample(read(measured.registry.render()), "miocooker_state") == 1.0


def test_a_command_by_action_by_who_asked_and_by_what_came_of_it():
  measured = metrics.Gateway()
  measured.commanded("start", "page", {"ok": True, "program": "kuaizhu"}, .5)
  measured.commanded("hold", "mqtt", {"ok": True}, .2)
  measured.commanded("start", "alice", {"ok": True}, .1, "stewing")  # a hold recipe started the guarded way
  measured.commanded("start", "mqtt", {"ok": True, "program": None}, .1)  # a raw profile
  measured.commanded("sing a song", "mqtt", {"ok": False}, .1)
  text = measured.registry.render()
  assert "sing" not in text
  samples = read(text)
  assert sample(samples, "miocooker_programs_started_total", program="kuaizhu", source="page") == 1.0
  assert sample(samples, "miocooker_programs_started_total", program="hold", source="mqtt") == 1.0
  assert sample(samples, "miocooker_programs_started_total", program="stewing", source="alice") == 1.0
  assert sample(samples, "miocooker_programs_started_total", program="raw", source="mqtt") == 1.0
  assert sample(samples, "miocooker_commands_total", action="other", result="failed", source="mqtt") == 1.0
  assert sample(samples, "miocooker_commands_total", action="start", result="ok", source="page") == 1.0
  assert sample(samples, "miocooker_command_duration_seconds_count", action="start") == 3.0
  assert sample(samples, "miocooker_command_duration_seconds_bucket", action="start", le="0.25") == 2.0
  assert sample(samples, "miocooker_command_duration_seconds_bucket", action="start", le="0.5") == 3.0
  assert sample(samples, "miocooker_command_duration_seconds_bucket", action="hold", le="1.0") == 1.0


def test_a_request_is_named_by_the_path_the_code_gives_it():
  named = SimpleNamespace(match_info=SimpleNamespace(
    route=SimpleNamespace(resource=SimpleNamespace(canonical="/api/state"))))
  assert metrics.route(named) == "/api/state"
  lost = SimpleNamespace(match_info=SimpleNamespace(route=SimpleNamespace(name="SystemRoute")))
  assert metrics.route(lost) == "other"


def test_what_yandex_asked_and_what_came_of_it():
  measured = metrics.Alice()
  adapter = SimpleNamespace(duration_id="miocooker-01-duration",
                            recipe_ids=lambda: {"miocooker-01-sweet_rice": "sweet_rice"})
  devices = [
    {"id": "miocooker-01", "capabilities": [cap(ON, False)]},
    {"id": "miocooker-01", "capabilities": [cap(MODE, "baking"), cap(RANGE, 70)]},
    {"id": "miocooker-01-duration", "capabilities": [cap(MODE, "one")]},
    {"id": "miocooker-01-sweet_rice", "capabilities": [cap(ON, True)]},
    {"id": "miocooker-01", "capabilities": [{"type": "devices.capabilities.color_setting",
                                              "state": {"instance": "rgb", "value": 1}}]},
  ]
  codes = [None, "DEVICE_BUSY", "INVALID_VALUE", None, "INVALID_ACTION"]
  measured.commanded(adapter, devices, [answer(device, code) for device, code in zip(devices, codes)])
  measured.asked([{"id": "miocooker-01", "capabilities": []}, {"id": "b", "error_code": "DEVICE_UNREACHABLE"}])
  measured.answered("/api/state", "ok", .1)
  measured.answered("/api/command", "DEVICE_BUSY", .5)
  measured.answered("/api/command", "DEVICE_UNREACHABLE", 2)
  samples = read(measured.registry.render())
  for kind, result in (("off", "done"), ("program+temperature", "DEVICE_BUSY"), ("duration", "INVALID_VALUE"),
                       ("recipe", "done"), ("other", "INVALID_ACTION")):
    assert sample(samples, "miocooker_alice_actions_total", action=kind, result=result) == 1.0
  assert sample(samples, "miocooker_alice_queries_total", result="online") == 1.0
  assert sample(samples, "miocooker_alice_queries_total", result="DEVICE_UNREACHABLE") == 1.0
  assert sample(samples, "miocooker_alice_gateway_requests_total", path="/api/command", result="DEVICE_BUSY") == 1.0
  assert sample(samples, "miocooker_alice_gateway_requests_total", path="/api/command", result="DEVICE_UNREACHABLE") == 1.0
  assert sample(samples, "miocooker_alice_gateway_request_duration_seconds_bucket", path="/api/command", le="1.0") == 1.0
  assert sample(samples, "miocooker_alice_gateway_last_success_timestamp_seconds") > 1_700_000_000


def test_what_is_read_at_the_moment_of_the_reading(tmp_path):
  measured = metrics.Alice()
  journal = Journal(tmp_path / "alice.sqlite3")
  adapter = SimpleNamespace(
    config=SimpleNamespace(allow_start=True), journal=journal, selected="baking", selected_until=float("inf"),
    available_programs=lambda: {"baking": "cake"}, found_online=True)
  measured.watch(adapter, SimpleNamespace(is_linked=lambda: True), SimpleNamespace(backlog=(2, True)))
  journal.claim("request-1", [{"id": "miocooker-01"}])
  journal.put("uncertain", True)
  samples = read(measured.registry.render())
  assert sample(samples, "miocooker_alice_linked") == 1.0
  assert sample(samples, "miocooker_alice_allow_start") == 1.0
  assert sample(samples, "miocooker_alice_uncertain_command") == 1.0
  assert sample(samples, "miocooker_alice_device_online") == 1.0
  assert sample(samples, "miocooker_alice_selected_program_info", program="baking") == 1.0
  assert sample(samples, "miocooker_alice_notifications_pending") == 2.0
  assert sample(samples, "miocooker_alice_callback_blocked") == 1.0
  assert sample(samples, "miocooker_alice_journal_rows") == 1.0
  adapter.selected_until = 0  # the choice ran out
  journal.put("uncertain", False)
  samples = read(measured.registry.render())
  assert all(metric != "miocooker_alice_selected_program_info" for metric, _ in samples)
  assert sample(samples, "miocooker_alice_uncertain_command") == 0.0
  journal.close()
