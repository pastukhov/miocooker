# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""Built-in cooking profiles and the cooker model groups they apply to.

Each profile encodes a complete temperature curve that the cooker executes
after `set_start`. The built-in ones are the factory menus of the cookers,
captured from the Mi Home app. See NOTICE for the sources.
"""

import json
from dataclasses import dataclass
from importlib import resources

PROFILE_LENGTHS = {228, 242}
DEFAULT_GROUP = "MODEL_NORMAL_GROUP1"
MODEL_GROUPS = {
  "chunmi.cooker.press1": "MODEL_PRESSURE",
  "chunmi.cooker.press2": "MODEL_PRESSURE",
  "chunmi.cooker.normal1": "MODEL_NORMAL1",
  "chunmi.cooker.normal2": "MODEL_NORMAL_GROUP1",
  "chunmi.cooker.normal3": "MODEL_NORMAL_GROUP2",
  "chunmi.cooker.normal4": "MODEL_NORMAL_GROUP2",
  "chunmi.cooker.normal5": "MODEL_NORMAL_GROUP1",
}
SUPPORTED_MODELS = tuple(MODEL_GROUPS)


@dataclass(frozen=True)
class Program:
  id: str
  menu: str
  name: str
  name_ru: str
  description: str
  description_ru: str


PROGRAMS = {
  "jingzhu": Program("jingzhu", "0001", "Jingzhu", "Рис (обычный)",
                     "60 minutes cooking for tasty rice", "60 минут, рассыпчатый рис"),
  "kuaizhu": Program("kuaizhu", "0002", "Kuaizhu", "Рис (быстрый)",
                     "Quick 40 minutes cooking", "40 минут, быстрый рецепт"),
  "zhuzhou": Program("zhuzhou", "0003", "Zhuzhou", "Каша",
                     "Cooking on slow fire from 40 minutes to 4 hours",
                     "Каша на медленном огне, 40 минут – 4 часа"),
  "baowen": Program("baowen", "0004", "Baowen", "Подогрев",
                     "Keeping warm at 73 degrees", "Поддержание 73 °C"),
  "cake": Program("cake", "0100", "Cake", "Торт",
                  "Baking for 40-60 minutes", "Выпечка, 40–60 минут"),
  "yoghurt": Program("yoghurt", "0101", "Yoghurt", "Йогурт",
                     "6-12 hours for yogurt fermentation", "Сквашивание йогурта, 6–12 часов"),
  "refan": Program("refan", "0102", "Refan", "Разогрев риса",
                   "Cooking rice at 90 degrees", "Разогрев готового риса при 90 °C"),
  "cooking": Program("cooking", "0103", "Cooking", "Варка",
                     "Steaming at 100 degrees", "Варка и приготовление на пару при 100 °C"),
  "sweet_rice": Program("sweet_rice", "0104", "Sweet rice", "Клейкий рис",
                        "70 minutes cooking to preserve taste of the food",
                        "70 минут для клейкого риса"),
  "quick_rice": Program("quick_rice", "0105", "Quick rice", "Рис экспресс",
                        "Cooking for 30 minutes", "30 минут"),
}
PROGRAM_BY_MENU = {program.menu: program for program in PROGRAMS.values()}


def _load() -> dict[str, dict[str, str]]:
  """Load the default menu profiles as sent by the cooker's own firmware."""
  data = json.loads(resources.files("miocooker").joinpath("data/profiles.json").read_text("utf-8"))
  return data


PROFILES = _load()


def group_for_model(model: str | None) -> str:
  return MODEL_GROUPS.get(model or "", DEFAULT_GROUP)


def profile_hex(group: str, program: str) -> str:
  """Return the profile for a built-in program of a model group."""
  try:
    return PROFILES[group][program]
  except KeyError:
    raise ValueError(f"Program {program!r} is not available for {group}") from None


@dataclass(frozen=True)
class ProfileTimes:
  """What the header of a profile says about time, in minutes."""
  minutes: int  # the duration the profile starts with
  minutes_max: int
  minutes_min: int

  @property
  def settable(self) -> bool:
    """The app lets the time be chosen when the two limits differ."""
    return self.minutes_max != self.minutes_min


def checksum(payload: bytes) -> int:
  """CRC-16/CCITT-FALSE, as the cooker and the Mi Home app compute it."""
  crc = 0
  for byte in payload:
    crc ^= byte << 8
    for _ in range(8):
      crc = ((crc << 1) ^ 0x1021) if crc & 0x8000 else crc << 1
  return crc & 0xFFFF


def profile_times(profile: str) -> ProfileTimes:
  """Read the time fields from the header of a profile.

  The layout is the one the Mi Home plugin's CookProfile class uses: the
  recipe id, flags and index, the duration as hours and minutes, then the
  longest and the shortest duration allowed, also as hours and minutes.
  """
  raw = bytes.fromhex(profile)

  def length(offset: int) -> int:
    return raw[offset] * 60 + raw[offset + 1]

  return ProfileTimes(length(3), length(5), length(7))


def with_duration(profile: str, minutes: int) -> str:
  """The profile with another duration, set the way the app sets it.

  Only the two bytes of the duration change; the temperature steps stay as
  the app leaves them. The checksum at the end covers the whole profile.
  """
  times = profile_times(profile)
  if not times.settable:
    raise ValueError(f"The duration of this program is fixed at {times.minutes} minutes")
  if not isinstance(minutes, int) or isinstance(minutes, bool) or not times.minutes_min <= minutes <= times.minutes_max:
    raise ValueError(f"The duration must be from {times.minutes_min} to {times.minutes_max} minutes")
  data = bytearray(bytes.fromhex(profile))
  data[3], data[4] = divmod(minutes, 60)
  crc = checksum(data[:-2])
  data[-2], data[-1] = crc >> 8, crc & 0xFF
  return data.hex()


def valid_profile_hex(profile: str) -> bool:
  return len(profile) in PROFILE_LENGTHS and all(c in "0123456789abcdefABCDEF" for c in profile)


def program_for_menu(menu: str) -> Program | None:
  return PROGRAM_BY_MENU.get(menu.upper().zfill(4))
