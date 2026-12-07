# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""English and Russian labels for cooker modes and cooking stages."""

MODES = {
  "waiting": ("Waiting", "Ожидание"),
  "running": ("Running", "Готовка"),
  "autokeepwarm": ("Auto keep warm", "Автоподогрев"),
  "cooking": ("Cooking", "Готовка"),
  "finish": ("Finished", "Готово"),
  "finisha": ("Finished", "Готово"),
  "keepwarm": ("Keep warm", "Подогрев"),
  "keep_temp": ("Keep temperature", "Поддержание температуры"),
  "notice": ("Notice", "Уведомление"),
  "offline": ("Offline", "Не в сети"),
  "online": ("Online", "В сети"),
  "precook": ("Scheduled", "Отложенный старт"),
  "resume": ("Resumed", "Продолжение"),
  "resumep": ("Resumed", "Продолжение"),
  "start": ("Starting", "Запуск"),
  "startp": ("Starting", "Запуск"),
  "cancel": ("Cancelled", "Отменено"),
}

STAGES = {
  0: ("Preheat", "Быстрый прогрев"),
  1: ("Water absorption", "Набор воды"),
  2: ("Boiling", "Кипячение"),
  3: ("Gelatinization", "Клейстеризация"),
  4: ("Simmering", "Томление"),
  5: ("Boiling", "Кипячение"),
  7: ("Boiling", "Кипячение"),
  8: ("Keeping rice warm", "Подогрев риса"),
  10: ("Final gelatinization", "Финальная клейстеризация"),
  16: ("Finished", "Готово"),
  17: ("Finished", "Готово"),
  18: ("Finished", "Готово"),
}

ACTIVE_MODES = frozenset({"running", "precook", "cooking", "start", "startp", "resume", "resumep"})
KEEP_WARM_MODES = frozenset({"autokeepwarm", "keepwarm", "keep_temp"})


def mode_label(mode: str, language: str = "ru") -> str:
  labels = MODES.get(mode)
  return labels[language == "ru"] if labels else mode


def stage_label(state: int | None, language: str = "ru") -> str | None:
  if state is None:
    return None
  labels = STAGES.get(state)
  return labels[language == "ru"] if labels else f"Stage {state}"


def russian_form(number: int, one: str, few: str, many: str) -> str:
  """The form of a word after a number: 1 зубчик, 2 зубчика, 5 зубчиков."""
  if number % 10 == 1 and number % 100 != 11:
    return one
  if number % 10 in (2, 3, 4) and number % 100 not in (12, 13, 14):
    return few
  return many


_HOURS = ("час", "часа", "часов", "hour", "hours")
_MINUTES = ("минута", "минуты", "минут", "minute", "minutes")


def _unit(value: int, language: str, forms: tuple, *, after: bool = False) -> str:
  """The unit that follows a number; `after` is the form for «от» and «до»."""
  if language != "ru":
    return forms[3] if value == 1 else forms[4]
  if after:
    return forms[1] if value % 10 == 1 and value % 100 != 11 else forms[2]
  return russian_form(value, *forms[:3])


def _in_words(minutes: int, language: str, *, after: bool = False) -> str:
  """A number of minutes in words: 40 минут, 1 час 30 минут, 24 часа."""
  hours, rest = divmod(minutes, 60)
  parts = []
  if hours:
    parts.append(f"{hours} {_unit(hours, language, _HOURS, after=after)}")
  if rest or not hours:
    parts.append(f"{rest} {_unit(rest, language, _MINUTES, after=after)}")
  return " ".join(parts)


def duration_text(minutes: int | None, minutes_max: int | None = None, language: str = "ru") -> str:
  """How long a program takes: one length, or the range the app offers."""
  if minutes is None:
    return "—"
  if minutes_max is None or minutes_max == minutes:
    return _in_words(minutes, language)
  low_hours, low_rest = divmod(minutes, 60)
  high_hours, high_rest = divmod(minutes_max, 60)
  whole_hours = low_rest == 0 and high_rest == 0
  if whole_hours or (low_hours == 0 and high_hours == 0):  # one unit serves both numbers
    scale = 60 if whole_hours else 1
    low, high = minutes // scale, minutes_max // scale
    unit = _unit(high, language, _HOURS if whole_hours else _MINUTES, after=language == "ru")
    return f"от {low} до {high} {unit}" if language == "ru" else f"{low}–{high} {unit}"
  if language == "ru":  # от 40 минут до 4 часов
    return f"от {_in_words(minutes, language, after=True)} до {_in_words(minutes_max, language, after=True)}"
  return f"{_in_words(minutes, language)} to {_in_words(minutes_max, language)}"
