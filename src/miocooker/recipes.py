# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""One concrete dish for every program, with its amounts for the bowl of the cooker.

The dishes are written for a bowl of BASE_LITRES litres. The grams and the
millilitres follow the volume of the bowl the gateway serves, so that a dish
fills it as it was meant to; what is counted does not change, nor does the
water that boiling, steaming or a bain-marie needs. The cup is the one that
comes with the cooker, 160 g of rice, and the bowl's own marks stand for its
cups. The dishes are written for the programs; none has been cooked on a
cooker yet, as the README says.
"""

from dataclasses import dataclass

from .labels import russian_form

BASE_LITRES = 3.0

# A unit: its Russian forms after 1, 2–4 and 5 or more, and its English ones.
UNITS = {
  "g": ("г", "г", "г", "g", "g"),
  "ml": ("мл", "мл", "мл", "ml", "ml"),
  "pc": ("шт.", "шт.", "шт.", "pc", "pcs"),
  "tbsp": ("ст. л.", "ст. л.", "ст. л.", "tbsp", "tbsp"),
  "tsp": ("ч. л.", "ч. л.", "ч. л.", "tsp", "tsp"),
  "cup": ("мерный стакан", "мерных стакана", "мерных стаканов", "measuring cup", "measuring cups"),
  "clove": ("зубчик", "зубчика", "зубчиков", "clove", "cloves"),
  "leaf": ("лист", "листа", "листьев", "leaf", "leaves"),
  "packet": ("пакетик", "пакетика", "пакетиков", "sachet", "sachets"),
}
POURED = frozenset({"g", "ml"})  # what follows the bowl unless the recipe says otherwise


@dataclass(frozen=True)
class Item:
  """One ingredient.

  `amount` is a number, a text written as it stands ("до линии «2»", with
  `amount_en` in English) or None for what is added to taste. A number in grams
  or millilitres follows the bowl unless `fixed` is set: the water that eggs
  boil in does not grow with it.
  """
  name: str
  name_en: str
  amount: float | str | None = None
  unit: str = ""
  amount_en: str | None = None
  note: str = ""
  note_en: str = ""
  fixed: bool = False


@dataclass(frozen=True)
class Recipe:
  """A dish, its amounts at the base bowl and how it is made.

  `minutes` and `temperature` are the dish's own where the cook sets them: the
  page then offers them as the program's values. `note` may name `{litres}`
  and `{cups}`.
  """
  title: str
  title_en: str
  servings: int | None  # at the base bowl; None where the dish is not portioned
  items: tuple[Item, ...]
  steps: tuple[str, ...]
  steps_en: tuple[str, ...]
  note: str = ""
  note_en: str = ""
  minutes: int | None = None
  temperature: int | None = None


def item(name, name_en, amount=None, unit="", note="", note_en="", *, amount_en=None, fixed=False) -> Item:
  return Item(name, name_en, amount, unit, amount_en, note, note_en, fixed)


# The marks of the 3-litre bowl: on one side the rice scale, numbered 1 to 5, the left column for
# short-grain rice and the right one for long-grain; on the other side the porridge scale, a drop
# between "1杯米" (thick porridge, one cup of rice) on the left and "1/2杯米" (thin) on the right.
RICE_WATER = item("Вода", "Water", "до линии «2»", note="на стороне чаши с цифрами 1–5",
                  amount_en="up to the “2” line", note_en="on the side of the bowl numbered 1 to 5")
STEAM_WATER = item("Вода", "Water", "не выше линии «2»", note="для паровой корзины; сторона чаши с цифрами 1–5",
                   amount_en="no higher than the “2” line",
                   note_en="for the steam basket, on the side of the bowl numbered 1 to 5")
RINSE = ("промыть, меняя воду, пока она не станет прозрачной",
         "rinsed, changing the water until it runs clear")
BAY = item("Лавровый лист", "Bay leaf", 1, "leaf")
SALT = item("Соль", "Salt")

RECIPES = {
  "jingzhu": Recipe(
    "Белый рис на гарнир", "White rice", 4,
    (
      item("Рис", "Rice", 2, "cup", *RINSE),
      RICE_WATER,
      item("Сливочное масло", "Butter", 20, "g", fixed=True),
      SALT,
    ),
    (
      "Отмерьте рис стаканом из комплекта и промойте его в миске.",
      "Налейте воду до линии «2»: левая шкала — для круглозёрного риса, правая — для длиннозёрного.",
      "Добавьте соль и масло по вкусу, закройте крышку и нажмите «Запустить». Через час рис готов.",
    ),
    (
      "Measure the rice with the cup that came with the cooker and rinse it in a bowl.",
      "Add water up to the “2” line: the left scale is for short-grain rice, the right one for long-grain.",
      "Season and add the butter to taste, close the lid and press Start. The rice is ready in an hour.",
    ),
    note="В чашу {litres} л входит до {cups} риса. Для суши и роллов так же варят круглозёрный рис.",
    note_en="A {litres} L bowl takes up to {cups} of rice. For sushi and rolls cook short-grain rice the same way.",
  ),
  "kuaizhu": Recipe(
    "Быстрый рис", "Quick rice", 4,
    (item("Рис", "Rice", 2, "cup", *RINSE), RICE_WATER, SALT),
    (
      "Отмерьте рис стаканом из комплекта и промойте его в миске.",
      "Налейте воду до линии «2»: левая шкала — для круглозёрного риса, правая — для длиннозёрного.",
      "Посолите, закройте крышку и нажмите «Запустить». Через 40 минут рис готов.",
    ),
    (
      "Measure the rice with the cup that came with the cooker and rinse it in a bowl.",
      "Add water up to the “2” line: the left scale is for short-grain rice, the right one for long-grain.",
      "Add salt, close the lid and press Start. The rice is ready in 40 minutes.",
    ),
    note="В чашу {litres} л входит до {cups} риса. На одного-двух хватит одного стакана: вода — до отметки «1».",
    note_en="A {litres} L bowl takes up to {cups} of rice. One cup is enough for one or two: water up to the “1” mark.",
  ),
  "quick_rice": Recipe(
    "Экспресс-рис", "Express rice", 4,
    (item("Рис", "Rice", 2, "cup", *RINSE), RICE_WATER, SALT),
    (
      "Отмерьте рис стаканом из комплекта и промойте его в миске.",
      "Налейте воду до линии «2»: левая шкала — для круглозёрного риса, правая — для длиннозёрного.",
      "Посолите, закройте крышку и нажмите «Запустить». Через полчаса рис готов.",
    ),
    (
      "Measure the rice with the cup that came with the cooker and rinse it in a bowl.",
      "Add water up to the “2” line: the left scale is for short-grain rice, the right one for long-grain.",
      "Add salt, close the lid and press Start. The rice is ready in half an hour.",
    ),
    note="В чашу {litres} л входит до {cups} риса. На одного-двух хватит одного стакана: вода — до отметки «1».",
    note_en="A {litres} L bowl takes up to {cups} of rice. One cup is enough for one or two: water up to the “1” mark.",
  ),
  "sweet_rice": Recipe(
    "Клейкий рис к азиатским блюдам", "Glutinous rice", 4,
    (
      item("Рис клейкий (сладкий)", "Glutinous (sweet) rice", 2, "cup"),
      item("Вода", "Water", "до линии «2»", note="по левой шкале, для круглозёрного риса",
           amount_en="up to the “2” line", note_en="on the left, short-grain scale"),
      SALT,
    ),
    (
      "Промойте рис. Чтобы зёрна остались отдельными, замочите его на два часа и слейте воду.",
      "Засыпьте рис в чашу и налейте воду до линии «2» по левой шкале; для замоченного риса — чуть ниже.",
      "Закройте крышку и нажмите «Запустить»: 1 час 10 минут.",
    ),
    (
      "Rinse the rice. For separate grains, soak it for two hours and drain it.",
      "Tip the rice into the bowl and add water up to the “2” line on the left scale, a little below it for soaked rice.",
      "Close the lid and press Start: 1 hour 10 minutes.",
    ),
    note="Для суши и роллов нужен не клейкий, а обычный круглозёрный рис: варите его программой «Рис (обычный)».",
    note_en="Sushi and rolls call not for glutinous rice but for plain short-grain rice: cook that with the Rice program.",
  ),
  "zhuzhou": Recipe(
    "Рисовая каша", "Rice porridge", 4,
    (
      item("Рис круглозёрный", "Short-grain rice", 1, "cup", *RINSE),
      item("Вода", "Water", "до верхней линии у капли", note="противоположная сторона чаши, надпись 稠 粥 稀",
           amount_en="up to the upper line beside the drop", note_en="the other side of the bowl, under 稠 粥 稀"),
      item("Сахар", "Sugar", 1, "tbsp"),
      item("Сливочное масло", "Butter", 20, "g", fixed=True),
      SALT,
    ),
    (
      "Промойте рис. В программу «Каша» кладут не больше одного стакана.",
      "Налейте воду до верхней линии у значка с каплей — там, где слева написано «1杯米». Добавьте соль и сахар.",
      "Закройте крышку и нажмите «Запустить»: полтора часа. Дольше, до четырёх часов, — если хотите кашу погуще.",
      "Положите масло в готовую кашу и перемешайте.",
    ),
    (
      "Rinse the rice. The Porridge program takes no more than one cup.",
      "Add water up to the upper line beside the drop, where “1杯米” stands on the left, and the salt and sugar.",
      "Close the lid and press Start: an hour and a half. Cook longer, up to four hours, for a thicker porridge.",
      "Stir the butter into the finished porridge.",
    ),
    note="Для жидкой каши возьмите полстакана риса: вода до той же линии, по правой шкале («1/2杯米»). "
         "Для молочной каши половину воды замените молоком.",
    note_en="For a thin porridge take half a cup of rice: water up to the same line, by the right scale (“1/2杯米”). "
            "For a milk porridge replace half the water with milk.",
  ),
  "baowen": Recipe(
    "Тёплая каша к утру", "Porridge kept warm for breakfast", None,
    (item("Готовая каша, суп или гарнир", "Finished porridge, soup or a side dish", "1–1,5 л", amount_en="1–1.5 L"),),
    (
      "Сварите блюдо заранее — например, кашу вечером.",
      "Поставьте в поле «Длительность» время до завтрака, например 8 часов (480 минут), и нажмите «Запустить».",
      "Мультиварка будет держать блюдо при 73 °C и сама выключится, когда время выйдет.",
    ),
    (
      "Cook the dish beforehand: the porridge in the evening, say.",
      "Set Duration to the time until breakfast, 8 hours (480 minutes) for example, and press Start.",
      "The cooker keeps the dish at 73 °C and switches off by itself when the time is up.",
    ),
    note="Вкуснее всего блюдо в первые два часа подогрева, потом оно постепенно разваривается.",
    note_en="The dish is at its best in the first two hours of keeping warm; after that it gradually softens further.",
  ),
  "cake": Recipe(
    "Бисквит в мультиварке", "Sponge cake", 6,
    (
      item("Яйца", "Eggs", 3, "pc"),
      item("Сахар", "Sugar", 100, "g"),
      item("Мука пшеничная", "Wheat flour", 100, "g"),
      item("Разрыхлитель", "Baking powder", 1, "tsp"),
      item("Сливочное масло", "Butter", 20, "g", "растопить, и ещё немного для чаши", "melted, and a little more for the bowl"),
    ),
    (
      "Взбейте яйца с сахаром в светлую пышную пену, 5–7 минут.",
      "Всыпьте муку с разрыхлителем и перемешайте снизу вверх. Влейте растопленное масло и ещё раз перемешайте.",
      "Смажьте дно чаши маслом, вылейте тесто, закройте крышку и нажмите «Запустить»: 1 час.",
      "Проверьте зубочисткой: она должна выходить сухой. Дайте бисквиту 10 минут постоять и выньте его на решётку.",
    ),
    (
      "Whip the eggs with the sugar into a pale, thick foam, 5 to 7 minutes.",
      "Add the flour with the baking powder and fold it in from the bottom up. Pour in the melted butter and fold again.",
      "Grease the bottom of the bowl, pour in the batter, close the lid and press Start: 1 hour.",
      "Test with a toothpick: it should come out dry. Leave the cake 10 minutes in the bowl, then turn it out onto a rack.",
    ),
    note="Для шоколадного бисквита замените 20 г муки какао.",
    note_en="For a chocolate sponge replace 20 g of the flour with cocoa.",
  ),
  "yoghurt": Recipe(
    "Домашний йогурт", "Homemade yogurt", 8,
    (
      item("Молоко ультрапастеризованное", "UHT milk", 1000, "ml", "комнатной температуры", "at room temperature"),
      item("Закваска", "Yogurt starter", 1, "packet", "или 2 ст. л. йогурта с живыми культурами",
           "or 2 tbsp of yogurt with live cultures"),
      item("Сахар или варенье", "Sugar or jam"),
    ),
    (
      "Обдайте чашу и ложку кипятком.",
      "Размешайте закваску в молоке до однородности и вылейте в чашу.",
      "Закройте крышку и нажмите «Запустить»: 8 часов. Йогурт загустеет, когда остынет в холодильнике.",
      "Отложите несколько ложек как закваску на следующую партию.",
    ),
    (
      "Scald the bowl and the spoon with boiling water.",
      "Stir the starter into the milk until smooth and pour it into the bowl.",
      "Close the lid and press Start: 8 hours. The yogurt thickens as it cools in the refrigerator.",
      "Set a few spoonfuls aside as the starter for the next batch.",
    ),
    note="Не двигайте мультиварку, пока идёт программа: от толчков йогурт не загустеет.",
    note_en="Do not move the cooker while the program runs: a jolt keeps the yogurt from setting.",
  ),
  "refan": Recipe(
    "Разогрев варёного риса", "Reheating cooked rice", 4,
    (
      item("Готовый варёный рис", "Cooked rice", 600, "g", "из холодильника", "from the refrigerator"),
      item("Вода", "Water", 3, "tbsp"),
    ),
    (
      "Разрыхлите рис ложкой и равномерно полейте водой по краю чаши.",
      "Закройте крышку и нажмите «Запустить»: 30 минут.",
    ),
    (
      "Break the rice up with a spoon and sprinkle the water evenly around the edge of the bowl.",
      "Close the lid and press Start: 30 minutes.",
    ),
    note="Кашу разогревайте программой «Каша»: от этой она убегает.",
    note_en="Reheat porridge with the Porridge program: here it boils over.",
  ),
  "cooking": Recipe(
    "Куриный суп с овощами", "Chicken and vegetable soup", 4,
    (
      item("Куриное филе", "Chicken breast", 300, "g", "кубиками по 2 см", "in 2 cm cubes"),
      item("Картофель", "Potatoes", 2, "pc", "300 г, брусочками", "300 g, in sticks"),
      item("Морковь", "Carrot", 1, "pc", "кружками", "in rounds"),
      item("Лук репчатый", "Onion", 1, "pc", "мелко", "finely chopped"),
      item("Вода", "Water", 1500, "ml"),
      item("Соль", "Salt", 1, "tsp"),
      BAY,
    ),
    (
      "Нарежьте курицу, картофель, морковь и лук.",
      "Сложите всё в чашу, залейте водой — не выше двух третей чаши — и посолите.",
      "Закройте крышку и нажмите «Запустить»: 30 минут. Выньте лавровый лист.",
    ),
    (
      "Cut up the chicken, potatoes, carrot and onion.",
      "Put everything into the bowl, pour in the water, no higher than two thirds of the bowl, and add the salt.",
      "Close the lid and press Start: 30 minutes. Take out the bay leaf.",
    ),
    note="Курице на кости или говядине нужно дольше: поставьте в поле «Длительность» 60 минут.",
    note_en="Chicken on the bone or beef takes longer: set Duration to 60 minutes.",
  ),
  "steam": Recipe(
    "Овощи на пару", "Steamed vegetables", 4,
    (
      item("Картофель", "Potatoes", 400, "g", "кубиками по 2–3 см", "in 2–3 cm cubes"),
      item("Морковь", "Carrots", 200, "g", "кружками по 1 см", "in 1 cm rounds"),
      STEAM_WATER,
      SALT,
    ),
    (
      "Нарежьте овощи и сложите в паровую корзину.",
      "Налейте в чашу воду — не выше линии «2» на стороне чаши с цифрами — и поставьте корзину.",
      "Закройте крышку и нажмите «Запустить»: 20 минут. Посолите, когда овощи будут готовы.",
    ),
    (
      "Cut the vegetables and put them in the steam basket.",
      "Pour the water into the bowl, no higher than the “2” line on the numbered side of the bowl, "
      "and set the basket in.",
      "Close the lid and press Start: 20 minutes. Salt the vegetables when they are done.",
    ),
    note="Брокколи и кабачок готовы раньше: для них поставьте в поле «Длительность» 10 минут.",
    note_en="Broccoli and courgette cook sooner: for them set Duration to 10 minutes.",
  ),
  "boiling": Recipe(
    "Яйца в мешочек", "Soft-boiled eggs", 3,
    (
      item("Яйца", "Eggs", 6, "pc", "из холодильника", "from the refrigerator"),
      item("Вода", "Water", 1000, "ml", "холодная", "cold", fixed=True),
    ),
    (
      "Положите яйца в чашу и залейте холодной водой — на два пальца выше яиц.",
      "Закройте крышку и нажмите «Запустить»: 10 минут.",
      "Сразу переложите яйца в холодную воду, чтобы желток не затвердел.",
    ),
    (
      "Lay the eggs in the bowl and cover with cold water, two fingers above them.",
      "Close the lid and press Start: 10 minutes.",
      "At once transfer the eggs to cold water so that the yolk stays soft.",
    ),
    note="Для яиц вкрутую поставьте в поле «Длительность» 15 минут. Время отсчитывается с холодной воды.",
    note_en="For hard-boiled eggs set Duration to 15 minutes. The time counts from cold water.",
  ),
  "baby_food": Recipe(
    "Овощное пюре для малыша", "Vegetable purée for a baby", 3,
    (
      item("Картофель", "Potatoes", 200, "g"),
      item("Кабачок", "Courgette", 200, "g"),
      item("Морковь", "Carrot", 100, "g"),
      STEAM_WATER,
      item("Молоко или вода", "Milk or water", 100, "ml", "для пюре", "to purée with", fixed=True),
    ),
    (
      "Нарежьте овощи кусочками и сложите в паровую корзину.",
      "Налейте в чашу воду — не выше линии «2» на стороне чаши с цифрами, — поставьте корзину, закройте крышку "
      "и нажмите «Запустить»: 25 минут.",
      "Измельчите овощи блендером с молоком до гладкости и остудите до тёплого.",
    ),
    (
      "Cut the vegetables into pieces and put them in the steam basket.",
      "Pour the water into the bowl, no higher than the “2” line on the numbered side of the bowl, set in "
      "the basket, close the lid and press Start: 25 minutes.",
      "Purée the vegetables with the milk in a blender until smooth, and cool to lukewarm.",
    ),
    note="Соль и сахар детям до года не добавляют.",
    note_en="No salt or sugar for a baby under one year.",
  ),
  "macaroni": Recipe(
    "Макароны отварные", "Boiled macaroni", 3,
    (
      item("Макароны (рожки, перья)", "Macaroni (elbows, penne)", 200, "g"),
      item("Вода", "Water", 1500, "ml", "вскипятить в чайнике", "boiled in a kettle", fixed=True),
      item("Соль", "Salt", 1, "tsp"),
      item("Сливочное масло", "Butter", 20, "g", fixed=True),
    ),
    (
      "Залейте в чашу кипяток и всыпьте соль.",
      "Положите макароны, перемешайте, закройте крышку и нажмите «Запустить»: 12 минут.",
      "Откиньте на дуршлаг и заправьте маслом.",
    ),
    (
      "Pour the boiling water into the bowl and add the salt.",
      "Add the macaroni, stir, close the lid and press Start: 12 minutes.",
      "Drain and toss with the butter.",
    ),
  ),
  "pasta": Recipe(
    "Спагетти", "Spaghetti", 3,
    (
      item("Спагетти", "Spaghetti", 200, "g"),
      item("Вода", "Water", 1500, "ml", "вскипятить в чайнике", "boiled in a kettle", fixed=True),
      item("Соль", "Salt", 1, "tsp"),
      item("Оливковое масло", "Olive oil", 1, "tbsp"),
    ),
    (
      "Залейте в чашу кипяток и всыпьте соль.",
      "Опустите спагетти; через минуту размягчённые кончики погрузятся, и их можно перемешать. "
      "Закройте крышку и нажмите «Запустить»: 10 минут.",
      "Откиньте и заправьте маслом. Соус — в программе «Соус».",
    ),
    (
      "Pour the boiling water into the bowl and add the salt.",
      "Stand the spaghetti in the water; a minute later the softened ends can be pushed under and stirred in. "
      "Close the lid and press Start: 10 minutes.",
      "Drain and toss with the oil. The sauce is the Sauce program's recipe.",
    ),
  ),
  "pizza": Recipe(
    "Пицца в чаше", "Pizza in the bowl", 4,
    (
      item("Готовое дрожжевое тесто", "Ready-made pizza dough", 250, "g"),
      item("Томатный соус", "Tomato sauce", 3, "tbsp"),
      item("Сыр моцарелла", "Mozzarella", 150, "g", "натереть", "grated"),
      item("Ветчина или пепперони", "Ham or pepperoni", 100, "g"),
      item("Оливковое масло", "Olive oil", 1, "tbsp"),
    ),
    (
      "Смажьте дно чаши маслом и разомните тесто пальцами в корж толщиной около сантиметра.",
      "Смажьте корж соусом, выложите начинку и посыпьте сыром.",
      "Закройте крышку и нажмите «Запустить»: 50 минут.",
      "Посмотрите на корж: если он бледный, запустите ещё на 15 минут.",
    ),
    (
      "Oil the bottom of the bowl and press the dough out with your fingers into a crust about a centimetre thick.",
      "Spread the sauce over the crust, add the topping and scatter the cheese.",
      "Close the lid and press Start: 50 minutes.",
      "Look at the crust: if it is still pale, run the program for another 15 minutes.",
    ),
  ),
  "hold": Recipe(
    "Яйца на су-виде", "Sous-vide eggs", 3,
    (
      item("Яйца", "Eggs", 6, "pc"),
      item("Вода", "Water", 1500, "ml", "комнатной температуры", "at room temperature"),
    ),
    (
      "Положите яйца в чашу и залейте водой — чуть больше половины чаши.",
      "Оставьте 63 °C и 1 час 30 минут, закройте крышку и нажмите «Запустить».",
      "Время включает разогрев: холодная вода доходит до 63 °C примерно за 45 минут. "
      "У готового яйца белок нежный, а желток густой.",
    ),
    (
      "Lay the eggs in the bowl and pour in the water: a little over half the bowl.",
      "Leave 63 °C and 1 hour 30 minutes, close the lid and press Start.",
      "The time includes the heating up: cold water takes about 45 minutes to reach 63 °C. "
      "The white comes out tender and the yolk thick.",
    ),
    minutes=90, temperature=63,
  ),
  "stewing": Recipe(
    "Говядина, тушённая с овощами", "Beef stewed with vegetables", 4,
    (
      item("Говядина (лопатка или грудинка)", "Beef (chuck or brisket)", 700, "g", "кубиками по 3 см", "in 3 cm cubes"),
      item("Морковь", "Carrots", 2, "pc", "кружками", "in rounds"),
      item("Лук репчатый", "Onions", 2, "pc", "полукольцами", "in half-moons"),
      item("Томатная паста", "Tomato paste", 1, "tbsp"),
      item("Вода или бульон", "Water or stock", 500, "ml", "горячие", "hot"),
      item("Растительное масло", "Oil", 2, "tbsp"),
      BAY, SALT,
    ),
    (
      "Обжарьте мясо в масле до корочки, добавьте лук и морковь, через 5 минут — томатную пасту. "
      "Можно обойтись и без обжарки.",
      "Переложите всё в чашу, залейте горячей водой так, чтобы она едва покрывала мясо, добавьте соль и лавровый лист.",
      "Закройте крышку и нажмите «Запустить»: 2 часа при 95 °C.",
    ),
    (
      "Brown the meat in the oil, add the onions and carrots, and the tomato paste after 5 minutes. "
      "Frying can be left out.",
      "Transfer everything to the bowl, pour in the hot water so that it barely covers the meat, "
      "and add the salt and bay leaf.",
      "Close the lid and press Start: 2 hours at 95 °C.",
    ),
  ),
  "slow_cook": Recipe(
    "Пшённая каша с тыквой", "Millet porridge with pumpkin", 4,
    (
      item("Пшено", "Millet", 250, "g", "промыть горячей водой", "rinsed with hot water"),
      item("Тыква", "Pumpkin", 400, "g", "кубиками по 1,5 см", "in 1.5 cm cubes"),
      item("Молоко", "Milk", 700, "ml"),
      item("Вода", "Water", 300, "ml"),
      item("Сахар", "Sugar", 2, "tbsp"),
      item("Сливочное масло", "Butter", 30, "g"),
      SALT,
    ),
    (
      "Положите в чашу пшено, тыкву, соль и сахар, залейте молоком с водой — не выше двух третей чаши.",
      "Закройте крышку и нажмите «Запустить»: 4 часа при 90 °C.",
      "Заправьте готовую кашу маслом.",
    ),
    (
      "Put the millet, pumpkin, salt and sugar into the bowl, pour in the milk and water, "
      "no higher than two thirds of the bowl.",
      "Close the lid and press Start: 4 hours at 90 °C.",
      "Stir the butter into the finished porridge.",
    ),
  ),
  "aspic": Recipe(
    "Холодец", "Meat jelly (kholodets)", 8,
    (
      item("Свиные ножки", "Pork trotters", 600, "g", "замочить на два часа", "soaked for two hours"),
      item("Куриные окорочка", "Chicken legs", 400, "g"),
      item("Морковь", "Carrot", 1, "pc"),
      item("Лук репчатый", "Onion", 1, "pc"),
      item("Вода", "Water", 1000, "ml", "горячая", "hot"),
      item("Чеснок", "Garlic", 4, "clove", "в готовый бульон", "into the finished broth"),
      item("Лавровый лист", "Bay leaf", 2, "leaf"),
      item("Перец горошком", "Black peppercorns", 10, "pc"),
      SALT,
    ),
    (
      "Залейте ножки холодной водой, доведите до кипения в кастрюле на плите и слейте первый отвар.",
      "Переложите мясо в чашу, добавьте морковь, лук, перец и лавровый лист и залейте горячей водой так, "
      "чтобы она едва покрывала.",
      "Закройте крышку и нажмите «Запустить»: 6 часов при 96 °C.",
      "Разберите мясо, бульон процедите, посолите и смешайте с чесноком. Разложите по формам и уберите в холод на ночь.",
    ),
    (
      "Cover the trotters with cold water, bring to the boil in a pot on the stove and pour off the first broth.",
      "Transfer the meat to the bowl, add the carrot, onion, peppercorns and bay leaves, and pour in the hot water "
      "so that it barely covers everything.",
      "Close the lid and press Start: 6 hours at 96 °C.",
      "Take the meat off the bones, strain the broth, season with salt and mix in the garlic. "
      "Pour into moulds and leave overnight in the cold.",
    ),
  ),
  "fowl": Recipe(
    "Кролик в сметане", "Rabbit in sour cream", 4,
    (
      item("Кролик или утка", "Rabbit or duck", 800, "g", "порционными кусками", "in serving pieces"),
      item("Сметана", "Sour cream", 200, "g"),
      item("Лук репчатый", "Onions", 2, "pc", "полукольцами", "in half-moons"),
      item("Морковь", "Carrot", 1, "pc", "кружками", "in rounds"),
      item("Вода", "Water", 200, "ml", "горячая", "hot"),
      BAY,
      item("Соль и перец", "Salt and pepper"),
    ),
    (
      "Посолите и поперчите кролика. По желанию обжарьте куски до румяной корочки.",
      "В чашу положите кролика, лук и морковь, сверху сметану и воду.",
      "Закройте крышку и нажмите «Запустить»: 3 часа при 95 °C.",
    ),
    (
      "Season the rabbit with salt and pepper. Brown the pieces if you like.",
      "Put the rabbit, onions and carrots into the bowl, with the sour cream and water on top.",
      "Close the lid and press Start: 3 hours at 95 °C.",
    ),
  ),
  "sauce": Recipe(
    "Томатный соус к пасте", "Tomato sauce for pasta", 4,
    (
      item("Томаты в собственном соку", "Canned tomatoes", 800, "g", "или 1 кг свежих помидоров",
           "or 1 kg of fresh tomatoes"),
      item("Лук репчатый", "Onion", 1, "pc", "мелко", "finely chopped"),
      item("Чеснок", "Garlic", 3, "clove"),
      item("Оливковое масло", "Olive oil", 2, "tbsp"),
      item("Сахар", "Sugar", 1, "tsp"),
      item("Соль и базилик", "Salt and basil"),
    ),
    (
      "Измельчите лук и чеснок, помидоры порежьте прямо в банке или разомните.",
      "Сложите всё в чашу, добавьте соль, сахар и масло.",
      "Закройте крышку и нажмите «Запустить»: 45 минут при 90 °C. Соус уварится и загустеет.",
    ),
    (
      "Chop the onion and the garlic; cut the tomatoes up in the can or crush them by hand.",
      "Put everything into the bowl with the salt, sugar and oil.",
      "Close the lid and press Start: 45 minutes at 90 °C. The sauce cooks down and thickens.",
    ),
  ),
  "cheesecake": Recipe(
    "Чизкейк на водяной бане", "Cheesecake in a bain-marie", 8,
    (
      item("Сливочный сыр", "Cream cheese", 400, "g"),
      item("Яйца", "Eggs", 2, "pc"),
      item("Сахар", "Sugar", 100, "g"),
      item("Сливки 20–30% или сметана", "Cream (20–30% fat) or sour cream", 150, "ml"),
      item("Ванильный сахар", "Vanilla sugar", 1, "tsp"),
      item("Вода", "Water", 1000, "ml", "горячая, для бани", "hot, for the bain-marie", fixed=True),
    ),
    (
      "Затяните разъёмную форму 16–18 см снаружи фольгой в два слоя.",
      "Взбейте сыр с сахаром, по одному введите яйца и влейте сливки с ванилью. Вылейте в форму.",
      "Налейте в чашу горячую воду, поставьте форму — вода должна доходить до её середины, — закройте крышку "
      "и нажмите «Запустить»: 1 час 30 минут при 90 °C.",
      "Остудите в форме и уберите в холодильник на 4 часа.",
    ),
    (
      "Line the outside of a 16–18 cm springform tin with two layers of foil.",
      "Beat the cheese with the sugar, beat in the eggs one at a time and pour in the cream with the vanilla. "
      "Fill the tin.",
      "Pour the hot water into the bowl and set in the tin so that the water reaches halfway up it. "
      "Close the lid and press Start: 1 hour 30 minutes at 90 °C.",
      "Cool in the tin, then refrigerate for 4 hours.",
    ),
  ),
  "dessert": Recipe(
    "Крем-карамель", "Crème caramel", 4,
    (
      item("Яйца", "Eggs", 3, "pc"),
      item("Желтки", "Egg yolks", 2, "pc"),
      item("Сахар", "Sugar", 100, "g", "и ещё 4 ст. л. для карамели", "and 4 tbsp more for the caramel"),
      item("Молоко", "Milk", 300, "ml"),
      item("Сливки", "Cream", 300, "ml"),
      item("Ванильный сахар", "Vanilla sugar", 1, "tsp"),
      item("Вода", "Water", 1000, "ml", "горячая, для бани", "hot, for the bain-marie", fixed=True),
    ),
    (
      "Растопите 4 ст. л. сахара с 2 ст. л. воды до янтарного цвета и разлейте по четырём формочкам.",
      "Взбейте яйца с желтками и сахаром, влейте тёплое молоко со сливками и ванилью и процедите. "
      "Разлейте по формочкам.",
      "Поставьте формочки в чашу с горячей водой, накройте фольгой, закройте крышку и нажмите «Запустить»: "
      "1 час при 85 °C.",
      "Остудите и выдержите в холодильнике 4 часа, затем переверните на тарелку.",
    ),
    (
      "Melt 4 tbsp of the sugar with 2 tbsp of water to amber and divide among four ramekins.",
      "Beat the eggs, yolks and sugar, stir in the warm milk, cream and vanilla, and strain. "
      "Pour into the ramekins.",
      "Set the ramekins in the bowl of hot water, cover with foil, close the lid and press Start: 1 hour at 85 °C.",
      "Cool and refrigerate for 4 hours, then turn out onto plates.",
    ),
  ),
  "multicooker": Recipe(
    "Фрикадельки в томатном соусе", "Meatballs in tomato sauce", 4,
    (
      item("Фарш из говядины или индейки", "Minced beef or turkey", 500, "g"),
      item("Яйцо", "Egg", 1, "pc"),
      item("Лук репчатый", "Onions", 2, "pc", "одна луковица — тёртой в фарш", "one grated into the meat"),
      item("Томаты в собственном соку", "Canned tomatoes", 800, "g"),
      item("Сахар", "Sugar", 1, "tsp"),
      item("Растительное масло", "Oil", 1, "tbsp"),
      item("Соль и перец", "Salt and pepper"),
    ),
    (
      "Смешайте фарш с тёртой луковицей, яйцом, солью и перцем и скатайте фрикадельки диаметром 3–4 см.",
      "В чашу положите томаты и вторую луковицу, нарезанную, добавьте сахар, масло и соль, сверху фрикадельки.",
      "Оставьте 90 °C и 1 час, закройте крышку и нажмите «Запустить».",
    ),
    (
      "Mix the meat with the grated onion, the egg, salt and pepper, and roll meatballs 3–4 cm across.",
      "Put the tomatoes and the second onion, chopped, into the bowl with the sugar, oil and salt, "
      "and the meatballs on top.",
      "Leave 90 °C and 1 hour, close the lid and press Start.",
    ),
    minutes=60, temperature=90,
  ),
  "bread": Recipe(
    "Пшеничный хлеб в чаше", "Wheat bread in the bowl", 8,
    (
      item("Мука пшеничная", "Wheat flour", 300, "g"),
      item("Вода", "Water", 180, "ml", "тёплая", "warm"),
      item("Дрожжи сухие", "Dried yeast", 1, "tsp"),
      item("Сахар", "Sugar", 1, "tsp"),
      item("Соль", "Salt", 1, "tsp"),
      item("Сливочное масло", "Butter", 20, "g", "растопить, и ещё немного для чаши", "melted, and a little more for the bowl"),
    ),
    (
      "Растворите дрожжи и сахар в тёплой воде, вмешайте муку, соль и масло и месите 10 минут до гладкости.",
      "Смажьте дно чаши маслом, положите тесто, закройте крышку и нажмите «Запустить». Программа идёт в две ступени: "
      "час тесто подходит при 38 °C, затем 50 минут выпекается.",
      "Дайте хлебу 10 минут постоять и выньте его на решётку.",
    ),
    (
      "Dissolve the yeast and the sugar in the warm water, work in the flour, salt and butter, "
      "and knead for 10 minutes until smooth.",
      "Oil the bottom of the bowl, add the dough, close the lid and press Start. The program runs in two steps: "
      "an hour for the dough to rise at 38 °C, then 50 minutes of baking.",
      "Leave the bread 10 minutes in the bowl, then turn it out onto a rack.",
    ),
  ),
  "pilaf": Recipe(
    "Плов с курицей", "Chicken pilaf", 4,
    (
      item("Рис длиннозёрный (басмати или девзира)", "Long-grain rice (basmati or devzira)", 400, "g", *RINSE),
      item("Куриные бёдра без кости", "Boneless chicken thighs", 500, "g", "кубиками по 3 см", "in 3 cm cubes"),
      item("Морковь", "Carrots", 3, "pc", "соломкой", "in strips"),
      item("Лук репчатый", "Onions", 2, "pc", "полукольцами", "in half-moons"),
      item("Растительное масло", "Oil", 80, "ml"),
      item("Вода", "Water", 600, "ml", "горячая", "hot"),
      item("Чеснок", "Garlic", 3, "clove"),
      item("Зира, барбарис, соль", "Cumin, barberries, salt"),
    ),
    (
      "Разогрейте в сковороде масло, обжарьте лук и морковь 10 минут, добавьте курицу, зиру, барбарис и соль "
      "и жарьте ещё 10 минут.",
      "Выложите в чашу рис ровным слоем, поверх — содержимое сковороды, залейте горячей водой. Не перемешивайте.",
      "Закройте крышку и нажмите «Запустить». Программа идёт в две ступени: 15 минут при 96 °C, затем 30 минут "
      "при 85 °C.",
      "Дайте плову 10 минут постоять и разрыхлите его.",
    ),
    (
      "Heat the oil in a frying pan, fry the onions and carrots for 10 minutes, add the chicken, cumin, barberries "
      "and salt and fry for 10 minutes more.",
      "Spread the rice in an even layer in the bowl, spoon the pan over it and pour in the hot water. Do not stir.",
      "Close the lid and press Start. The program runs in two steps: 15 minutes at 96 °C, then 30 minutes at 85 °C.",
      "Leave the pilaf 10 minutes, then fluff it up.",
    ),
  ),
}


def rice_cups(litres: float) -> int:
  """How many cups of rice the bowl takes: five in 3 litres and eight in 4, by the maker's marks."""
  return 8 if litres >= 4 else 5 if litres >= 2.5 else 3


def _number(value: float, language: str) -> str:
  text = f"{value:.1f}"
  if text.endswith(".0"):
    text = text[:-2]
  return text.replace(".", ",") if language == "ru" else text


def _unit_text(unit: str, value: float, language: str) -> str:
  forms = UNITS[unit]
  if language != "ru":
    return forms[3] if value == 1 else forms[4]
  return russian_form(int(value), *forms[:3]) if float(value).is_integer() else forms[1]


def _measured(value: float, unit: str, language: str) -> str:
  """A poured amount rounded as a cook measures: 700 g stays, 933 becomes 925, 667 ml 650."""
  step = (10 if value < 300 else 50) if unit == "ml" else (5 if value < 100 else 10 if value < 300 else 25)
  value = round(value / step) * step
  if unit == "g" and value >= 1000:
    return f"{_number(value / 1000, language)} {'кг' if language == 'ru' else 'kg'}"
  return f"{_number(value, language)} {_unit_text(unit, value, language)}"


def _amount(item: Item, scale: float, language: str) -> str:
  if item.amount is None:
    return "по вкусу" if language == "ru" else "to taste"
  if isinstance(item.amount, str):
    text = item.amount_en if language != "ru" and item.amount_en else item.amount
    if not item.unit:
      return text
    return f"{text} {UNITS[item.unit][2 if language == 'ru' else 4]}".strip()
  if item.unit in POURED and not item.fixed:
    return _measured(item.amount * scale, item.unit, language)
  return f"{_number(item.amount, language)} {_unit_text(item.unit, item.amount, language)}".strip()


def _servings(count: int | None, scale: float, language: str) -> str | None:
  if count is None:
    return None
  count = round(count * scale)
  if language == "ru":
    return f"{count} {russian_form(count, 'порция', 'порции', 'порций')}"
  return f"{count} {'serving' if count == 1 else 'servings'}"


def bowl_text(litres: float, language: str = "ru") -> str:
  return f"на чашу {_number(litres, language)} л" if language == "ru" else f"for a {_number(litres, language)} L bowl"


def recipe_for(program: str, litres: float, language: str = "ru") -> dict | None:
  """The dish of a program with its amounts for a bowl of `litres`; None where the program has no dish."""
  recipe = RECIPES.get(program)
  if recipe is None:
    return None
  ru = language == "ru"
  scale = litres / BASE_LITRES
  cups = rice_cups(litres)
  return {
    "title": recipe.title if ru else recipe.title_en,
    "servings": _servings(recipe.servings, scale, language),
    "ingredients": [
      {"name": item.name if ru else item.name_en, "note": (item.note if ru else item.note_en) or None,
       "amount": _amount(item, scale, language)}
      for item in recipe.items
    ],
    "steps": list(recipe.steps if ru else recipe.steps_en),
    "note": (recipe.note if ru else recipe.note_en).format(
      litres=_number(litres, language),
      cups=f"{cups} {russian_form(cups, 'стакан', 'стакана', 'стаканов')}" if ru else f"{cups} cups",
    ) or None,
  }
