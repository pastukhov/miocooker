# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""The dish of every program, and its amounts for the bowl of the cooker."""

from miocooker import profiles, recipes
from miocooker.config import Config


def amounts(program, litres, language="ru", name=None):
  dish = recipes.recipe_for(program, litres, language)
  return [line["amount"] for line in dish["ingredients"] if name is None or line["name"] == name]


def test_every_program_has_a_dish_in_both_languages():
  offered = {name for programs in profiles.PROFILES.values() for name in programs}
  offered |= {profiles.HOLD.id, *profiles.HOLD_RECIPES, *profiles.CHAIN_RECIPES}
  assert offered == set(recipes.RECIPES)
  for program in offered:
    dish = recipes.RECIPES[program]
    # The same dish in both languages: as many ingredients and as many steps.
    assert len(dish.items) >= 1 and len(dish.steps) == len(dish.steps_en) >= 2, program
    assert all(item.name and item.name_en for item in dish.items), program
    for language, steps, start in (("ru", dish.steps, "Запустить"), ("en", dish.steps_en, "Start")):
      made = recipes.recipe_for(program, recipes.BASE_LITRES, language)
      assert made["title"] and made["steps"] == list(steps), (program, language)
      # Every ingredient is named and measured, and the dish ends at the page's button.
      assert all(line["name"] and line["amount"] for line in made["ingredients"]), (program, language)
      assert any(start in step for step in made["steps"]), (program, language)
      if language == "en":  # the marks of the bowl keep their characters; nothing else stays Russian
        written = [made["title"], *made["steps"], *[f"{line['name']} {line['note'] or ''} {line['amount']}"
                                                    for line in made["ingredients"]]]
        assert not any("А" <= character <= "я" for line in written for character in line), (program, written)
      # Short enough to read on a phone.
      assert max(map(len, made["steps"])) <= 200 and all(len(line["name"]) <= 60 for line in made["ingredients"])
    # A time and a water temperature of the cook's own stay inside what the gateway takes.
    if dish.minutes is not None:
      low, high = Config(None, None, None, None, "Мультиварка", "ru").water_targets
      assert profiles.HOLD_MINUTES[0] <= dish.minutes <= profiles.HOLD_MINUTES[1], program
      assert low <= dish.temperature <= high, program


def test_the_holds_dish_is_what_the_page_offers():
  # Sous-vide and the multicooker take the cook's own time and temperature: the page shows their dish's.
  assert (recipes.RECIPES["hold"].minutes, recipes.RECIPES["hold"].temperature) == (90, 63)
  for recipe in profiles.HOLD_RECIPES:
    water, minutes = profiles.HOLD_RECIPES[recipe]
    assert (recipes.RECIPES[recipe].minutes or minutes, recipes.RECIPES[recipe].temperature or water) == (minutes, water)


def test_what_follows_the_bowl_and_what_does_not():
  # At the bowl the dishes are written for, every amount is as it was written.
  assert amounts("stewing", 3) == ["700 г", "2 шт.", "2 шт.", "1 ст. л.", "500 мл", "2 ст. л.", "1 лист", "по вкусу"]
  assert amounts("aspic", 3, name="Чеснок") == ["4 зубчика"]
  assert amounts("zhuzhou", 3, name="Рис круглозёрный") == ["1 мерный стакан"]
  assert amounts("jingzhu", 3) == ["2 мерных стакана", "до линии «2»", "20 г", "по вкусу"]
  # A bowl a third larger takes a third more of what is poured, rounded as a cook measures...
  assert amounts("stewing", 4) == ["925 г", "2 шт.", "2 шт.", "1 ст. л.", "650 мл", "2 ст. л.", "1 лист", "по вкусу"]
  assert amounts("yoghurt", 4) == ["1350 мл", "1 пакетик", "по вкусу"]
  assert amounts("aspic", 6, name="Свиные ножки") == ["1,2 кг"]
  # The marks of the bowl are the same in every bowl: the rice goes to the line of its cups...
  assert amounts("zhuzhou", 3, name="Вода") == ["до верхней линии у капли"]
  assert amounts("sweet_rice", 4, name="Вода") == ["до линии «2»"]
  # ...as is the water under a steam basket, by the maker's limit for it.
  assert amounts("steam", 4, name="Вода") == ["не выше линии «2»"]
  # ...and not a drop more of what a boiling or a bain-marie needs.
  assert amounts("boiling", 4, name="Вода") == ["1000 мл"]
  assert amounts("cheesecake", 4, name="Вода") == ["1000 мл"]
  assert amounts("jingzhu", 4, name="Сливочное масло") == ["20 г"]


def test_portions_and_the_bowl():
  assert recipes.recipe_for("stewing", 3)["servings"] == "4 порции"
  assert recipes.recipe_for("stewing", 4)["servings"] == "5 порций"
  assert recipes.recipe_for("aspic", 4)["servings"] == "11 порций"
  assert recipes.recipe_for("baowen", 3)["servings"] is None  # a kept-warm dish is not portioned
  assert recipes.recipe_for("stewing", 4, "en")["servings"] == "5 servings"
  assert (recipes.bowl_text(3), recipes.bowl_text(3.5), recipes.bowl_text(4, "en")) == (
    "на чашу 3 л", "на чашу 3,5 л", "for a 4 L bowl")


def test_the_rice_the_bowl_takes():
  # By the maker's marks: five cups in 3 litres, eight in 4; the notes of the rice dishes say so.
  assert [recipes.rice_cups(litres) for litres in (2, 2.5, 3, 3.9, 4, 5)] == [3, 5, 5, 5, 8, 8]
  assert recipes.recipe_for("jingzhu", 4)["note"].startswith("В чашу 4 л входит до 8 стаканов риса.")
  assert recipes.recipe_for("jingzhu", 2)["note"].startswith("В чашу 2 л входит до 3 стакана риса.")
  assert recipes.recipe_for("kuaizhu", 4, "en")["note"].startswith("A 4 L bowl takes up to 8 cups of rice.")


def test_in_english_and_nothing_for_an_unknown_program():
  dish = recipes.recipe_for("stewing", 3, "en")
  assert (dish["title"], dish["ingredients"][0], dish["steps"][-1]) == (
    "Beef stewed with vegetables", {"name": "Beef (chuck or brisket)", "note": "in 3 cm cubes", "amount": "700 g"},
    "Close the lid and press Start: 2 hours at 95 °C.",
  )
  assert amounts("aspic", 3, "en") == [
    "600 g", "400 g", "1 pc", "1 pc", "1000 ml", "4 cloves", "2 leaves", "10 pcs", "to taste"]
  assert recipes.recipe_for("no-such-program", 3) is None
