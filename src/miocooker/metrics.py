# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""The numbers of a process, written in the text format Prometheus and VictoriaMetrics read.

Label values come from sets written in the code, never from a request: a value
anyone could choose would grow the series without end.
"""

import math
import os
import platform
from bisect import bisect_left
from datetime import datetime
from importlib.metadata import PackageNotFoundError, version
from time import monotonic, time

STARTED = time()
CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
# What a request, a poll of the cooker and a command may take, each in seconds.
REQUEST_SECONDS = (.005, .01, .025, .05, .1, .25, .5, 1.0, 2.5)
POLL_SECONDS = (.05, .1, .25, .5, 1.0, 2.0, 5.0, 10.0)
COMMAND_SECONDS = (.05, .1, .25, .5, 1.0, 2.0, 5.0, 10.0, 30.0, 60.0)
FINISHED = frozenset({"finish", "finisha"})
# A command's action is named by whoever sent it: only these names are kept.
KNOWN_ACTIONS = frozenset({"start", "stop", "hold", "settings", "status", "raw"})
CAPABILITIES = {
  "devices.capabilities.on_off": "on",
  "devices.capabilities.mode": "program",
  "devices.capabilities.range": "temperature",
}


def _escape(value) -> str:
  """A label value: a backslash, a quote or a line break would end it early."""
  return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _help(value) -> str:
  """A documentation line: only a backslash and a line break are special in it."""
  return str(value).replace("\\", "\\\\").replace("\n", "\\n")


def _number(value) -> str:
  if isinstance(value, int):
    return str(value)
  value = float(value)
  if math.isnan(value):
    return "NaN"
  if value == float("inf"):
    return "+Inf"
  if value == float("-inf"):
    return "-Inf"
  return repr(value)


def route(request) -> str:
  """The path a request was sent to, as the code names it: a request's own path could be anything."""
  resource = getattr(request.match_info.route, "resource", None)
  return resource.canonical if resource is not None else "other"


def _stamp(value) -> float | None:
  """Seconds since the epoch of a state's `updated_at`; None if it does not read as one."""
  try:
    return datetime.fromisoformat(value).timestamp()
  except (TypeError, ValueError):
    return None


class _Metric:
  """What the kinds of metric share: a line for each set of label values seen."""

  def __init__(self, kind, name, documentation, labels):
    self.kind, self.name, self.documentation = kind, name, documentation
    self.labels = tuple(sorted(labels))  # by name, as the readers of the format expect
    self.series = {}  # the label values, in that order, to what is kept for them

  def _key(self, labels: dict) -> tuple:
    if set(labels) != set(self.labels):
      raise ValueError(f"{self.name} takes the labels {', '.join(self.labels) or 'none'}")
    return tuple(str(labels[name]) for name in self.labels)

  def _line(self, name, pairs, value) -> str:
    text = ",".join(f'{label}="{_escape(item)}"' for label, item in pairs)
    return f"{name}{{{text}}} {_number(value)}\n" if text else f"{name} {_number(value)}\n"

  def render(self) -> str:
    text = f"# HELP {self.name} {_help(self.documentation)}\n# TYPE {self.name} {self.kind}\n"
    return text + "".join(self._lines(key, kept) for key, kept in sorted(self.series.items()))


class Counter(_Metric):
  """A number that only grows."""

  def __init__(self, name, documentation, labels=()):
    super().__init__("counter", name, documentation, labels)

  def add(self, amount=1, **labels) -> None:
    key = self._key(labels)
    self.series[key] = self.series.get(key, 0) + amount

  def _lines(self, key, value) -> str:
    return self._line(self.name, zip(self.labels, key), value)


class Gauge(_Metric):
  """A number as it is now.

  A gauge keeps one line: a value replaces the one before it, labels and all.
  None takes the line away, for something the gateway does not know.
  """

  def __init__(self, name, documentation, labels=()):
    super().__init__("gauge", name, documentation, labels)

  def set(self, value, **labels) -> None:
    self.series = {} if value is None else {self._key(labels): value}

  def _lines(self, key, value) -> str:
    return self._line(self.name, zip(self.labels, key), value)


class Histogram(_Metric):
  """How long things took: how many were no slower than each bound, the sum and the count."""

  def __init__(self, name, documentation, bounds, labels=()):
    super().__init__("histogram", name, documentation, labels)
    self.bounds = tuple(bounds)

  def observe(self, amount, **labels) -> None:
    key = self._key(labels)
    counts, total = self.series.get(key, ([0] * (len(self.bounds) + 1), 0.0))
    amount = max(amount, 0.0)
    counts[bisect_left(self.bounds, amount)] += 1  # as long as a bound, or slower; past the last: in the count only
    self.series[key] = counts, total + amount

  def _lines(self, key, kept) -> str:
    counts, total = kept
    own = tuple(zip(self.labels, key))
    lines, upto = [], 0
    for bound, count in zip(self.bounds, counts):
      upto += count
      lines.append(self._line(f"{self.name}_bucket", (*own, ("le", _number(bound))), upto))
    lines.append(self._line(f"{self.name}_bucket", (*own, ("le", "+Inf")), upto + counts[-1]))
    lines.append(self._line(f"{self.name}_sum", own, total))
    lines.append(self._line(f"{self.name}_count", own, upto + counts[-1]))
    return "".join(lines)


class Registry:
  """The metrics of one process, in the order they were made."""

  def __init__(self):
    self.metrics = []
    self.fresheners = []  # run before each reading; they set gauges from what is current

  def counter(self, name, documentation, labels=()) -> Counter:
    self.metrics.append(metric := Counter(name, documentation, labels))
    return metric

  def gauge(self, name, documentation, labels=()) -> Gauge:
    self.metrics.append(metric := Gauge(name, documentation, labels))
    return metric

  def histogram(self, name, documentation, bounds, labels=()) -> Histogram:
    self.metrics.append(metric := Histogram(name, documentation, bounds, labels))
    return metric

  def freshen(self, callback) -> None:
    self.fresheners.append(callback)

  def render(self) -> str:
    for freshen in self.fresheners:
      freshen()
    return "".join(metric.render() for metric in self.metrics)


def _resident() -> int | None:
  """The memory the process keeps in RAM, where /proc says so."""
  try:
    with open("/proc/self/statm", encoding="ascii") as stream:
      return int(stream.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")
  except (OSError, ValueError, IndexError):
    return None


def _version() -> str:
  try:
    return version("miocooker")
  except PackageNotFoundError:
    return "unknown"


def process(registry: Registry, component: str) -> None:
  """What holds for either service: its versions, when it started and its memory."""
  registry.gauge(
    "miocooker_build_info", "The version of miocooker and of Python, and which of the two services answers.",
    ["component", "python", "version"],
  ).set(1, component=component, python=platform.python_version(), version=_version())
  registry.gauge("process_start_time_seconds", "When the process started, in seconds since the epoch.").set(STARTED)
  memory = registry.gauge("process_resident_memory_bytes", "The memory the process keeps in RAM.")
  registry.freshen(lambda: memory.set(_resident()))


class Gateway:
  """What the bridge measures: the cooking, the cooker and itself."""

  def __init__(self):
    registry = self.registry = Registry()
    # The cooking
    self.state = registry.gauge(
      "miocooker_state", "The cooker now: 0 idle, 1 waiting for a scheduled start, 2 cooking, 3 keeping the dish warm.")
    self.reachable = registry.gauge(
      "miocooker_cooker_reachable", "1 while the cooker answers, 0 after three polls failed in a row.")
    self.temperature = registry.gauge("miocooker_temperature_celsius", "The temperature the page shows.")
    self.target = registry.gauge(
      "miocooker_target_temperature_celsius", "The water temperature a hold keeps, while one runs.")
    self.remaining = registry.gauge("miocooker_remaining_minutes", "Minutes left of the program that cooks.")
    self.keep_warm = registry.gauge(
      "miocooker_keep_warm_minutes", "Minutes since the program ended while the dish is kept warm.")
    self.program = registry.gauge("miocooker_program_info", "The program the cooker shows, by id, while it shows one.",
                                  ["program"])
    self.started = registry.counter(
      "miocooker_programs_started_total",
      "Programs started through the gateway, by program and by who asked: the page, MQTT or Alice.",
      ["program", "source"])
    self.ended = registry.counter(
      "miocooker_program_ends_total", "Programs that stopped cooking, by program and by how: completed or cancelled.",
      ["outcome", "program"])
    self.cooking = registry.counter("miocooker_cooking_seconds_total", "Seconds of cooking, by program.", ["program"])
    self.steps = registry.counter(
      "miocooker_recipe_steps_started_total",
      "Steps of the recipes in steps that the gateway started, by recipe and by step counted from 1.", ["recipe", "step"])
    # The cooker
    self.polls = registry.counter("miocooker_polls_total", "Asks of the cooker's state, by result: ok or the kind of the error.",
                                  ["result"])
    self.poll_duration = registry.histogram("miocooker_poll_duration_seconds", "How long an ask of the cooker's state took.",
                                            POLL_SECONDS)
    self.retries = registry.counter(
      "miocooker_miio_retries_total", "Requests to the cooker sent again after no answer or a busy reply.")
    self.last_poll = registry.gauge(
      "miocooker_last_poll_timestamp_seconds", "When the cooker last answered, in seconds since the epoch.")
    self.info = registry.counter("miocooker_info_requests_total",
                                 "Asks of the cooker's model and versions, by result: ok or failed.", ["result"])
    # Commands and MQTT
    self.commands = registry.counter(
      "miocooker_commands_total", "Commands run by the gateway, by action, by who asked and by result: ok or failed.",
      ["action", "result", "source"])
    self.command_duration = registry.histogram(
      "miocooker_command_duration_seconds", "How long a command took, by action.", COMMAND_SECONDS, ["action"])
    self.dropped = registry.counter("miocooker_commands_dropped_total", "Commands that never ran, by reason.", ["reason"])
    self.queued = registry.gauge("miocooker_command_queue", "Commands from MQTT waiting to run.")
    self.mqtt_connected = registry.gauge("miocooker_mqtt_connected", "1 while connected to the MQTT broker.")
    self.disconnections = registry.counter("miocooker_mqtt_disconnections_total", "Times the MQTT broker dropped the connection.")
    self.publications = registry.counter(
      "miocooker_mqtt_publications_total", "Messages given to the MQTT broker, by topic and by result: ok or failed.",
      ["result", "topic"])
    # The page
    self.http = registry.counter(
      "miocooker_http_requests_total", "Requests of the page's server, by method, by route and by status.",
      ["method", "route", "status"])
    self.http_duration = registry.histogram(
      "miocooker_http_request_duration_seconds", "How long a request of the page's server took, by route.",
      REQUEST_SECONDS, ["route"])
    process(registry, "gateway")

  def cooked(self, previous: dict | None, current: dict) -> None:
    """One state read: the gauges of now, and what became of the cooking seen before."""
    program = current.get("program")
    self.program.set(1 if program else None, program=program)
    # A scheduled start counts as cooking to the state; here it is told apart first.
    self.state.set(
      1 if current.get("mode") == "precook" else 2 if current.get("cooking")
      else 3 if current.get("keep_warm") else 0)
    self.temperature.set(current.get("temperature"))
    self.target.set(current.get("target"))
    self.remaining.set(current.get("remaining"))
    self.keep_warm.set(current.get("keep_warm_minutes"))
    if previous is not None and previous.get("cooking"):
      before = previous.get("program") or "unknown"
      then, now = _stamp(previous.get("updated_at")), _stamp(current.get("updated_at"))
      self.cooking.add(max(now - then, 0.0) if then is not None and now is not None else 0.0, program=before)
      if not current.get("cooking") or current.get("program") != previous.get("program"):
        # Done when the cooker keeps warm or says so; stopped, or swapped for another program, otherwise.
        done = not current.get("cooking") and (
          current.get("keep_warm") or current.get("finished") or current.get("mode") in FINISHED)
        self.ended.add(outcome="completed" if done else "cancelled", program=before)

  def commanded(self, action, source, result: dict, seconds, program=None) -> None:
    """A command to its end: what was asked, by who, and what came of it.

    `program` names a started program when the result alone does not.
    """
    action = action if action in KNOWN_ACTIONS else "other"
    self.command_duration.observe(seconds, action=action)
    self.commands.add(action=action, result="ok" if result["ok"] else "failed", source=source)
    if result["ok"] and action in ("start", "hold"):
      self.started.add(program=program or result.get("program") or ("hold" if action == "hold" else "raw"),
                       source=source)

  def served(self, method, route, status, seconds) -> None:
    """A request of the page's server."""
    self.http_duration.observe(seconds, route=route)
    self.http.add(method=method, route=route, status=status)

  def read(self, bridge, broker=None) -> str:
    """The page for whoever collects the numbers: the gauges of now, then everything."""
    self.reachable.set(None if bridge.reachable is None else int(bridge.reachable))
    self.last_poll.set(_stamp(bridge.state["updated_at"]) if bridge.state else None)
    if broker is not None:
      self.queued.set(broker.commands.qsize())
      self.mqtt_connected.set(int(broker.client.is_connected()))
    return self.registry.render()


class Alice:
  """What the adapter measures: what Yandex asks and is told, the gateway, and itself."""

  def __init__(self):
    registry = self.registry = Registry()
    # What Yandex asks and is told
    self.online = registry.gauge(
      "miocooker_alice_device_online", "1 when the adapter last found the cooker online for Yandex.")
    self.actions = registry.counter(
      "miocooker_alice_actions_total", "Commands Yandex sent, by kind and by what came of them: done or the error returned.",
      ["action", "result"])
    self.queries = registry.counter(
      "miocooker_alice_queries_total", "Asks from Yandex for the cooker's state, by what was answered: online or the error code.",
      ["result"])
    self.discoveries = registry.counter("miocooker_alice_discoveries_total", "Lists of its devices Yandex asked for.")
    self.notifications = registry.counter(
      "miocooker_alice_notifications_total", "Changes reported to Yandex, by kind and by what came of them.",
      ["kind", "result"])
    self.selected = registry.gauge(
      "miocooker_alice_selected_program_info", "The programme chosen by voice and waiting to be started, while one does.",
      ["program"])
    self.uncertain = registry.gauge(
      "miocooker_alice_uncertain_command",
      "1 after a start was not confirmed: Yandex's starts are refused until the cooker is seen idle.")
    self.allow_start = registry.gauge("miocooker_alice_allow_start", "The setting allow_start: whether Yandex may start the cooker.")
    # The gateway
    self.gateway = registry.counter(
      "miocooker_alice_gateway_requests_total", "Requests to the gateway's API, by path and by result.",
      ["path", "result"])
    self.gateway_duration = registry.histogram(
      "miocooker_alice_gateway_request_duration_seconds", "How long a request to the gateway took, by path.",
      REQUEST_SECONDS, ["path"])
    self.gateway_seen = registry.gauge(
      "miocooker_alice_gateway_last_success_timestamp_seconds", "When the gateway last answered, in seconds since the epoch.")
    # The adapter itself
    self.linked = registry.gauge("miocooker_alice_linked", "1 while the owner's Yandex account is linked.")
    self.http = registry.counter(
      "miocooker_alice_http_requests_total", "Requests the adapter answered, by method, by route and by status.",
      ["method", "route", "status"])
    self.http_duration = registry.histogram(
      "miocooker_alice_http_request_duration_seconds", "How long a request to the adapter took, by route.",
      REQUEST_SECONDS, ["route"])
    self.tokens = registry.counter(
      "miocooker_alice_oauth_tokens_total", "Tokens Yandex asked for, by grant and by result: issued or the refusal.",
      ["grant", "result"])
    self.logins = registry.counter(
      "miocooker_alice_logins_total", "Sign-ins of the owner on the linking page, by result: accepted or the refusal.",
      ["result"])
    self.blocked = registry.gauge(
      "miocooker_alice_callback_blocked",
      "1 when Yandex refused a report for good: reports stay off until the account is linked again.")
    self.pending = registry.gauge("miocooker_alice_notifications_pending", "Reports to Yandex waiting to be accepted.")
    self.journal_rows = registry.gauge(
      "miocooker_alice_journal_rows", "Commands kept in the adapter's journal, of the ten thousand it takes.")
    process(registry, "alice")

  def commanded(self, adapter, devices: list, answers: list) -> None:
    """What Yandex asked of each device in one command, and what came of it."""
    recipes = set(adapter.recipe_ids())
    for device, answer in zip(devices, answers, strict=True):
      caps = device["capabilities"]
      off = any(cap["type"] == "devices.capabilities.on_off" and cap["state"]["value"] is False for cap in caps)
      if device["id"] == adapter.duration_id:
        kind = "duration"
      elif device["id"] in recipes:
        kind = "recipe"
      else:
        kind = "off" if off else "+".join(sorted({CAPABILITIES[cap["type"]] for cap in caps if cap["type"] in CAPABILITIES})) or "other"
      state = answer["capabilities"][0]["state"]["action_result"]
      self.actions.add(action=kind, result="done" if state["status"] == "DONE" else state["error_code"])

  def asked(self, answers: list) -> None:
    """What was answered to one ask for the states of devices."""
    for answer in answers:
      self.queries.add(result=answer.get("error_code") or "online")

  def answered(self, path, result, seconds) -> None:
    """A request to the gateway's API to its end."""
    self.gateway_duration.observe(seconds, path=path)
    self.gateway.add(path=path, result=result)
    if result == "ok":
      self.gateway_seen.set(time())

  def served(self, method, route, status, seconds) -> None:
    """A request the adapter answered."""
    self.http_duration.observe(seconds, route=route)
    self.http.add(method=method, route=route, status=status)

  def watch(self, adapter, auth, notifier=None) -> None:
    """Before each reading, what changes on its own: the link, the barrier, a programme waiting, the reports."""
    def refresh():
      self.linked.set(int(auth.is_linked()))
      self.online.set(None if adapter.found_online is None else int(adapter.found_online))
      self.allow_start.set(int(adapter.config.allow_start))
      self.uncertain.set(int(bool(adapter.journal.get("uncertain", False))))
      self.journal_rows.set(adapter.journal.size())
      waiting = adapter.selected_until > monotonic() and adapter.selected in adapter.available_programs()
      self.selected.set(1 if waiting else None, program=adapter.selected)
      if notifier is not None:
        pending, blocked = notifier.backlog
        self.pending.set(pending)
        self.blocked.set(int(blocked))

    self.registry.freshen(refresh)

  def read(self) -> str:
    return self.registry.render()
