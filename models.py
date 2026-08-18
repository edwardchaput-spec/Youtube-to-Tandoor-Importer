from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any, Iterable

from errors import InputError


_BULLET_RE = re.compile(r"^\s*(?:[-*•‣▪◦]+|\d+[.)])\s*")


def _clean_text(value: Any, *, maximum: int, field: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise InputError(f"The extracted {field} was not valid text.", code="invalid_recipe")
    return " ".join(value.strip().split())[:maximum]


def _clean_list(
    value: Any,
    *,
    field: str,
    maximum_items: int,
    maximum_length: int,
) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = value.splitlines()
    if not isinstance(value, list):
        raise InputError(
            f"The extracted {field} were not returned as a list.",
            code="invalid_recipe",
        )

    result: list[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str):
            continue
        for line in item.splitlines():
            clean = _BULLET_RE.sub("", " ".join(line.strip().split()))
            clean = clean[:maximum_length].strip()
            key = clean.casefold()
            if clean and key not in seen:
                seen.add(key)
                result.append(clean)
            if len(result) >= maximum_items:
                return result
    return result


def _first(payload: dict[str, Any], names: Iterable[str]) -> Any:
    for name in names:
        value = payload.get(name)
        if value not in (None, "", []):
            return value
    return None


@dataclass(frozen=True)
class RecipeData:
    title_original: str
    title_en: str
    description_en: str
    ingredients_en: list[str]
    steps_en: list[str]
    tags: list[str]
    source_language: str
    servings: str
    confidence: float
    warnings: list[str]

    @classmethod
    def from_model_payload(
        cls,
        payload: Any,
        *,
        fallback_title: str = "",
        max_tags: int = 12,
    ) -> "RecipeData":
        if not isinstance(payload, dict):
            raise InputError(
                "The recipe extractor returned an invalid structure.",
                code="invalid_recipe",
            )

        title_original = _clean_text(
            _first(payload, ("title_original", "title", "name")) or fallback_title,
            maximum=160,
            field="original title",
        )
        title_en = _clean_text(
            payload.get("title_en"), maximum=160, field="translated title"
        )
        description = _clean_text(
            _first(payload, ("description_en", "description")),
            maximum=2000,
            field="description",
        )
        ingredients = _clean_list(
            _first(payload, ("ingredients_en", "ingredients")),
            field="ingredients",
            maximum_items=80,
            maximum_length=300,
        )
        steps = _clean_list(
            _first(payload, ("steps_en", "steps")),
            field="steps",
            maximum_items=80,
            maximum_length=1200,
        )
        tags = _clean_list(
            payload.get("tags"),
            field="tags",
            maximum_items=max_tags,
            maximum_length=60,
        )
        source_language = _clean_text(
            payload.get("source_language"), maximum=80, field="source language"
        )
        servings = _clean_text(
            payload.get("servings"), maximum=80, field="servings"
        )
        warnings = _clean_list(
            payload.get("warnings"),
            field="warnings",
            maximum_items=10,
            maximum_length=300,
        )

        raw_confidence = payload.get("confidence", 0.5)
        try:
            confidence = max(0.0, min(float(raw_confidence), 1.0))
        except (TypeError, ValueError):
            confidence = 0.5

        if not title_original:
            raise InputError(
                "No recipe title could be identified in the video.",
                code="recipe_not_found",
            )
        if not ingredients:
            raise InputError(
                "No reliable ingredient list could be identified in the video.",
                code="recipe_not_found",
            )
        if not steps:
            raise InputError(
                "No reliable cooking steps could be identified in the video.",
                code="recipe_not_found",
            )

        return cls(
            title_original=title_original,
            title_en=title_en,
            description_en=description,
            ingredients_en=ingredients,
            steps_en=steps,
            tags=tags,
            source_language=source_language,
            servings=servings,
            confidence=confidence,
            warnings=warnings,
        )

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @staticmethod
    def json_schema(max_tags: int = 12) -> dict[str, Any]:
        return {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "title_original": {"type": "string", "maxLength": 160},
                "title_en": {"type": "string", "maxLength": 160},
                "description_en": {"type": "string", "maxLength": 2000},
                "ingredients_en": {
                    "type": "array",
                    "items": {"type": "string", "maxLength": 300},
                    "maxItems": 80,
                },
                "steps_en": {
                    "type": "array",
                    "items": {"type": "string", "maxLength": 1200},
                    "maxItems": 80,
                },
                "tags": {
                    "type": "array",
                    "items": {"type": "string", "maxLength": 60},
                    "maxItems": max_tags,
                },
                "source_language": {"type": "string", "maxLength": 80},
                "servings": {"type": "string", "maxLength": 80},
                "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                "warnings": {
                    "type": "array",
                    "items": {"type": "string", "maxLength": 300},
                    "maxItems": 10,
                },
            },
            "required": [
                "title_original",
                "title_en",
                "description_en",
                "ingredients_en",
                "steps_en",
                "tags",
                "source_language",
                "servings",
                "confidence",
                "warnings",
            ],
        }


def clamp_recipe_name(title_original: str, title_translated: str, max_len: int = 128) -> str:
    original = " ".join((title_original or "Imported recipe").strip().split())
    translated = " ".join((title_translated or "").strip().split())
    if translated and translated.casefold() != original.casefold():
        value = f"{original} ({translated})"
    else:
        value = original
    if len(value) <= max_len:
        return value
    return value[: max(1, max_len - 1)].rstrip() + "…"
