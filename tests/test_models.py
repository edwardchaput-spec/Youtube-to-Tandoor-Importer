from __future__ import annotations

import unittest

from errors import InputError
from models import RecipeData, clamp_recipe_name


class RecipeDataTests(unittest.TestCase):
    def test_validates_and_cleans_multilingual_recipe(self):
        recipe = RecipeData.from_model_payload(
            {
                "title_original": "  麻婆豆腐  ",
                "title_en": "Mapo tofu",
                "description_en": "A spicy tofu dish.",
                "ingredients_en": ["• 400 g tofu", "400 g tofu", "2 tbsp chili bean paste"],
                "steps_en": ["1. Cube the tofu", "2. Simmer the sauce"],
                "tags": ["Chinese", "Dinner"],
                "source_language": "Chinese",
                "servings": "4",
                "confidence": 0.91,
                "warnings": [],
            }
        )
        self.assertEqual(recipe.title_original, "麻婆豆腐")
        self.assertEqual(recipe.ingredients_en[0], "400 g tofu")
        self.assertEqual(len(recipe.ingredients_en), 2)
        self.assertEqual(recipe.steps_en[0], "Cube the tofu")

    def test_rejects_missing_recipe_sections(self):
        with self.assertRaisesRegex(InputError, "ingredient"):
            RecipeData.from_model_payload(
                {
                    "title_original": "Tea",
                    "ingredients_en": [],
                    "steps_en": ["Steep the tea"],
                }
            )

    def test_caps_tags_and_lengths(self):
        recipe = RecipeData.from_model_payload(
            {
                "title_original": "Soup",
                "ingredients_en": ["water"],
                "steps_en": ["boil"],
                "tags": [f"tag-{index}" for index in range(30)],
            },
            max_tags=5,
        )
        self.assertEqual(len(recipe.tags), 5)

    def test_name_is_bounded_and_bilingual(self):
        name = clamp_recipe_name("麻婆豆腐", "Mapo tofu", 128)
        self.assertEqual(name, "麻婆豆腐 (Mapo tofu)")
        self.assertLessEqual(len(clamp_recipe_name("x" * 200, "y" * 200)), 128)

    def test_schema_disallows_extra_fields(self):
        schema = RecipeData.json_schema()
        self.assertFalse(schema["additionalProperties"])
        self.assertIn("ingredients_en", schema["required"])


if __name__ == "__main__":
    unittest.main()

