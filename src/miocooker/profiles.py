# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""Built-in cooking profiles and the cooker model groups they apply to.

Each profile encodes a complete temperature curve that the cooker executes
after `set_start`. The built-in ones are the factory menus of the cookers,
captured from the Mi Home app. See NOTICE for the sources.
"""

import json
from dataclasses import dataclass
from datetime import datetime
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


# A description is one line for the cook: what the program is for and, where it has
# a neighbour much like it, what tells them apart. The page shows it under the list,
# next to the time and the temperature, so it names the dish instead of repeating them.
PROGRAMS = {
  "jingzhu": Program("jingzhu", "0001", "Jingzhu", "Рис (обычный)",
                     "Plain white rice: the standard program, an hour", "Обычный белый рис: программа на час"),
  "kuaizhu": Program("kuaizhu", "0002", "Kuaizhu", "Рис (быстрый)",
                     "The same rice, faster: 40 minutes instead of an hour",
                     "Тот же рис, но быстрее: 40 минут вместо часа"),
  "zhuzhou": Program("zhuzhou", "0003", "Zhuzhou", "Каша",
                     "Porridge from rice and other grains, on a low heat",
                     "Каша из риса и других круп на слабом нагреве"),
  "baowen": Program("baowen", "0004", "Baowen", "Подогрев",
                    "Keeps a ready dish warm at 73 °C", "Держит готовое блюдо тёплым при 73 °C"),
  "cake": Program("cake", "0100", "Cake", "Торт",
                  "Baking in the bowl: sponge cake, muffin, pie", "Выпечка в чаше: бисквит, кекс, пирог"),
  "yoghurt": Program("yoghurt", "0101", "Yoghurt", "Йогурт",
                     "Holds about 40 °C while the yogurt sets", "Держит около 40 °C, пока йогурт сквашивается"),
  "refan": Program("refan", "0102", "Refan", "Разогрев риса",
                   "Reheats cooked rice that has gone cold", "Разогревает готовый остывший рис"),
  "cooking": Program("cooking", "0103", "Soup", "Суп",
                     "Soups and broths; steamed vegetables, fish or patties",
                     "Супы и бульоны; на пару — овощи, рыба, котлеты"),
  "sweet_rice": Program("sweet_rice", "0104", "Sweet rice", "Клейкий рис",
                        "Sticky rice for sushi, rolls and Asian dishes",
                        "Липкий рис для суши, роллов и азиатских блюд"),
  "quick_rice": Program("quick_rice", "0105", "Quick rice", "Рис экспресс",
                        "The quickest way to cook rice: half an hour", "Самый быстрый способ сварить рис: полчаса"),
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


def _sealed(data: bytearray) -> str:
  """The packet with the checksum of all its other bytes at the end."""
  data[-2], data[-1] = divmod(checksum(data[:-2]), 256)
  return data.hex()


def sealed(profile: str) -> str:
  """The same profile with its checksum computed afresh.

  The app sends nothing else: two of the factory profiles carry a checksum
  that does not match their bytes.
  """
  return _sealed(bytearray(bytes.fromhex(profile)))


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
  return _sealed(data)


# Single-stage presets: a factory curve of the normal cookers with another duration,
# the factory program and its minutes. The appliance reports the base menu for each.
PRESETS = {
  "steam": ("cooking", 20), "boiling": ("cooking", 10), "baby_food": ("cooking", 25),
  "macaroni": ("cooking", 12), "pasta": ("cooking", 10), "pizza": ("cake", 50),
}
PROGRAMS.update({
  "steam": Program("steam", "0103", "Steam", "На пару", "Vegetables, fish or patties in the steam basket",
                   "Овощи, рыба или котлеты в паровой корзине"),
  "boiling": Program("boiling", "0103", "Boil", "Варка", "Boiling in water: eggs, dumplings, potatoes",
                     "Варка в кипящей воде: яйца, пельмени, картофель"),
  "baby_food": Program("baby_food", "0103", "Baby food", "Детское питание",
                       "Steamed vegetables or meat for baby food", "Овощи или мясо на пару — для детского пюре"),
  "macaroni": Program("macaroni", "0103", "Macaroni", "Макароны", "Macaroni in boiling water: 12 minutes",
                      "Макароны в кипящей воде: 12 минут"),
  "pasta": Program("pasta", "0103", "Pasta", "Паста", "Spaghetti and other pasta: 10 minutes",
                   "Спагетти и другая паста: 10 минут"),
  "pizza": Program("pizza", "0100", "Pizza", "Пицца", "A pizza in the bowl: baked for 50 minutes",
                   "Пицца в чаше: выпечка 50 минут"),
})
for group_name, group_profiles in PROFILES.items():
  if group_name != "MODEL_PRESSURE":
    for recipe, (base, minutes) in PRESETS.items():
      group_profiles[recipe] = with_duration(group_profiles[base], minutes)


SCHEDULE_FLAG = 0x40  # byte 2: the program may be given a time to be ready
READY_FLAG = 0x80     # byte 9: bytes 9 and 10 then say at what time of day the dish is ready
KEEP_WARM_FLAG = 0x20  # byte 2: the program may end in the cooker keeping the dish warm
WARMTH_FLAG = 0x80     # byte 10: this profile does, the way the app sets its switch
MINUTES_A_DAY = 24 * 60


def can_schedule(profile: str) -> bool:
  """Whether the program may be started later, which the cooker offers by a ready time."""
  return bool(bytes.fromhex(profile)[2] & SCHEDULE_FLAG)


def ready_time(profile: str) -> tuple[int, int]:
  """The hour and minute of the day a scheduled profile says the dish is ready at."""
  data = bytes.fromhex(profile)
  return data[9] & 0x7f, data[10] & 0x7f


def with_delay(profile: str, minutes: int, now: datetime) -> str:
  """The profile with its start `minutes` from now, set the way the app sets it.

  The cooker is told the time of day the dish is to be ready, in the hours and
  minutes of bytes 9 and 10; it starts by itself when the duration of the
  program is left. The clock of the cooker is taken to agree with `now`, and
  the start is never earlier than asked: it is the next whole minute plus the
  delay. A time of day that lies past midnight is simply tomorrow's, on the
  cooker as in the app, so a porridge may be ready in the morning; the delay
  and the program together have to stay within a day for that to be unambiguous.
  """
  if not can_schedule(profile):
    raise ValueError("This program cannot be started later")
  if type(minutes) is not int or minutes < 1:
    raise ValueError("The delay must be a whole number of minutes, at least 1")
  duration = profile_times(profile).minutes
  if minutes + duration >= MINUTES_A_DAY:
    raise ValueError("The delay and the program together must stay within a day")
  ready = now.hour * 60 + now.minute + int(now.second > 0) + minutes + duration
  data = bytearray(bytes.fromhex(profile))
  data[9] = READY_FLAG | ready // 60 % 24
  data[10] = (data[10] & READY_FLAG) | ready % 60
  return _sealed(data)


def can_keep_warm(profile: str) -> bool:
  """Whether the cooker may keep the dish warm after the program, which the Mi Home app offers by its switch."""
  return bool(bytes.fromhex(profile)[2] & KEEP_WARM_FLAG)


def with_keep_warm(profile: str, on: bool) -> str:
  """The profile with the cooker keeping the dish warm after the program, or not.

  One bit of byte 10 changes, the one the minute of the ready time shares; a
  later start keeps it. The checksum at the end covers the whole profile.
  """
  if not can_keep_warm(profile):
    raise ValueError("This program cannot keep the dish warm afterwards")
  if type(on) is not bool:
    raise ValueError("Keeping the dish warm afterwards is on or off")
  data = bytearray(bytes.fromhex(profile))
  data[10] = data[10] | WARMTH_FLAG if on else data[10] & 0x7f
  return _sealed(data)


def keep_warm_choice(profile: str, asked: bool | None, saved: bool) -> bool | None:
  """Whether to ask the cooker to keep the dish warm after this program.

  What a command asks for comes first, else the setting the gateway saved.
  A program that may not keep warm gets nothing, unless it was asked to.
  """
  if can_keep_warm(profile):
    return saved if asked is None else asked
  if asked is not None:
    raise ValueError("This program cannot keep the dish warm afterwards")
  return None


def named_profile(group: str, program: str) -> str:
  """The hex profile a program id stands for; a raw profile stands for itself."""
  program = program.strip().lower()
  return program if valid_profile_hex(program) else profile_hex(group, program)


HOLD = Program("hold", "", "Sous-vide", "Су-вид",
               "Food in a bag cooked in water at an exact temperature",
               "Продукт в пакете готовится в воде при точной температуре")
HOLD_PROGRAM = "yoghurt"
HOLD_POWER = 16  # with the factory 3, 5 and 2 a target above 40 °C is reached only very slowly
HOLD_TARGETS = (30, 85)  # °C for the bottom sensor
HOLD_MINUTES = (1, 720)
_HOLD_HEAD = bytes.fromhex("0f27030091")
_HOLD_LOW, _HOLD_HIGH = 0x27, 0x28


def _hold_layout(profile: str) -> tuple[list[int], list[int]]:
  """Offsets of the five temperature bytes and of the three powers in a yoghurt packet."""
  raw = bytes.fromhex(profile)
  head = raw.find(_HOLD_HEAD)
  band = [] if head < 0 else [offset for offset in range(head + 1, len(raw) - 2)
                              if raw[offset] in (_HOLD_LOW, _HOLD_HIGH)]
  powers = [band[0] + 1, band[1] + 1, band[3] + 2] if len(band) == 5 else []
  if len(band) != 5 or tuple(raw[offset] for offset in powers) != (0x03, 0x05, 0x02):
    raise ValueError("This cooker model has no known constant-temperature program")
  return band, powers


def holds(group: str) -> bool:
  """Whether the yoghurt packet of a model group is laid out as a hold needs."""
  try:
    _hold_layout(PROFILES[group][HOLD_PROGRAM])
  except ValueError:
    return False
  return True


def hold_profile(group: str, target: int, minutes: int) -> str:
  """The packet of a constant-temperature hold: the yoghurt program with another target.

  `target` is for the bottom sensor. The temperature band of the yoghurt packet
  moves to it and its three powers rise to HOLD_POWER. The time becomes
  `minutes`; the shortest allowed time is cleared, so that less than the
  factory six hours is accepted.
  """
  if type(target) is not int or not HOLD_TARGETS[0] <= target <= HOLD_TARGETS[1]:
    raise ValueError(f"The temperature must be from {HOLD_TARGETS[0]} to {HOLD_TARGETS[1]} °C")
  if type(minutes) is not int or not HOLD_MINUTES[0] <= minutes <= HOLD_MINUTES[1]:
    raise ValueError(f"The duration must be from {HOLD_MINUTES[0]} to {HOLD_MINUTES[1]} minutes")
  data = bytearray(bytes.fromhex(PROFILES[group][HOLD_PROGRAM]))
  band, powers = _hold_layout(PROFILES[group][HOLD_PROGRAM])
  for offset in band:
    data[offset] = target - 1 if data[offset] == _HOLD_LOW else target
  for offset in powers:
    data[offset] = HOLD_POWER
  data[3], data[4] = divmod(minutes, 60)
  data[7] = data[8] = 0
  return _sealed(data)


# Recipes that are a hold at one temperature of the water in °C, and their minutes.
# The time includes the heating up, which is slow from cold water.
HOLD_RECIPES = {
  "stewing": (95, 120), "slow_cook": (90, 240), "aspic": (96, 360), "fowl": (95, 180),
  "sauce": (90, 45), "cheesecake": (90, 90), "dessert": (85, 60), "multicooker": (90, 60),
}
# The hold recipes whose temperature and time are the cook's to set.
MANUAL_RECIPES = frozenset({"multicooker"})
PROGRAMS.update({
  "stewing": Program("stewing", "", "Stewing", "Тушение", "Meat, poultry, vegetables and stews, stewed for a long time",
                     "Мясо, птица, овощи и рагу: долгое тушение"),
  "slow_cook": Program("slow_cook", "", "Slow cook", "Томление",
                       "Like stewing, but longer and at a lower temperature",
                       "Как тушение, но дольше и при меньшей температуре"),
  "aspic": Program("aspic", "", "Aspic", "Холодец", "Aspic: long on a low heat, so that the broth sets",
                   "Долго на слабом огне, чтобы бульон застыл"),
  "fowl": Program("fowl", "", "Fowl", "Дичь", "Game and tough meat, stewed until tender",
                  "Дичь и жёсткое мясо: тушить до мягкости"),
  "sauce": Program("sauce", "", "Sauce", "Соус", "Sauces and gravy, reduced on a low heat",
                   "Соус и подлива увариваются на слабом нагреве"),
  "cheesecake": Program("cheesecake", "", "Cheesecake", "Чизкейк", "Cheesecake or casserole in a bain-marie",
                        "Чизкейк или запеканка на водяной бане"),
  "dessert": Program("dessert", "", "Dessert", "Десерты", "Custard, mousse and other desserts in a bain-marie",
                     "Крем, мусс и другие десерты на водяной бане"),
  "multicooker": Program("multicooker", "", "Multicooker", "Мультиповар",
                         "Your own recipe: your temperature and time", "Свой рецепт: температура и время — ваши"),
})


# Recipes in steps, each a hold at a water temperature ("hold", °C, minutes) or a built-in program
# with its minutes. The gateway starts the next step when the cooker ends the one before it.
CHAIN_RECIPES = {
  "bread": (("hold", 38, 60), ("cake", None, 50)),  # the dough rises, then bakes
  "pilaf": (("hold", 96, 15), ("hold", 85, 30)),  # boils, then simmers
}
PROGRAMS.update({
  "bread": Program("bread", "", "Bread", "Хлеб", "Dough rises an hour at 38 °C, then bakes 50 minutes",
                   "Тесто подходит час, затем хлеб печётся 50 минут"),
  "pilaf": Program("pilaf", "", "Pilaf", "Плов", "Boils 15 minutes, then simmers half an hour at 85 °C",
                   "15 минут кипит, затем полчаса томится при 85 °C"),
})


def valid_profile_hex(profile: str) -> bool:
  return len(profile) in PROFILE_LENGTHS and all(c in "0123456789abcdefABCDEF" for c in profile)


def program_for_menu(menu: str) -> Program | None:
  return PROGRAM_BY_MENU.get(menu.upper().zfill(4))
