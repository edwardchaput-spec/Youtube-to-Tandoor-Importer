from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import requests

from config import Settings
from errors import ExternalServiceError
from models import RecipeData, clamp_recipe_name
from youtube import pick_thumbnail


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class TandoorResult:
    recipe_id: int
    recipe_name: str
    warnings: list[str] = field(default_factory=list)


class TandoorClient:
    def __init__(self, settings: Settings, session: requests.Session | None = None) -> None:
        self.settings = settings
        self.session = session or requests.Session()

    def _headers(self, *, json_mode: bool = True) -> dict[str, str]:
        headers = {"Authorization": f"Bearer {self.settings.tandoor_api_token}"}
        if json_mode:
            headers["Content-Type"] = "application/json"
        if self.settings.tandoor_host_header:
            headers["Host"] = self.settings.tandoor_host_header
        return headers

    def _ensure_configured(self) -> None:
        if not self.settings.tandoor_base_url or not self.settings.tandoor_api_token:
            raise ExternalServiceError(
                "Tandoor",
                "Tandoor is not configured.",
                detail="TANDOOR_BASE_URL or TANDOOR_API_TOKEN missing",
                retryable=False,
                code="tandoor_not_configured",
            )

    def _request(
        self,
        method: str,
        path: str,
        *,
        timeout: int = 30,
        json_data: dict[str, Any] | None = None,
        params: dict[str, str] | None = None,
    ) -> requests.Response:
        self._ensure_configured()
        try:
            response = self.session.request(
                method,
                f"{self.settings.tandoor_base_url}{path}",
                headers=self._headers(json_mode=json_data is not None),
                json=json_data,
                params=params,
                timeout=(10, timeout),
                allow_redirects=False,
            )
        except requests.Timeout as exc:
            raise ExternalServiceError(
                "Tandoor",
                "Tandoor did not respond in time.",
                detail=f"{method} {path} timed out after {timeout}s",
                code="tandoor_transport_error",
            ) from exc
        except requests.RequestException as exc:
            raise ExternalServiceError(
                "Tandoor",
                "Tandoor is temporarily unavailable.",
                detail=str(exc),
                code="tandoor_transport_error",
            ) from exc
        return response

    @staticmethod
    def _response_json(response: requests.Response, operation: str) -> dict[str, Any]:
        try:
            payload = response.json()
        except ValueError as exc:
            raise ExternalServiceError(
                "Tandoor",
                f"Tandoor returned unreadable data while {operation}.",
                detail=str(exc),
            ) from exc
        if not isinstance(payload, dict):
            raise ExternalServiceError(
                "Tandoor", f"Tandoor returned invalid data while {operation}."
            )
        return payload

    @staticmethod
    def _safe_thumbnail(url: str) -> str:
        try:
            parsed = urlsplit(url)
        except ValueError:
            return ""
        host = (parsed.hostname or "").lower()
        allowed = host == "ytimg.com" or host.endswith(".ytimg.com") or host.endswith(".ggpht.com")
        return url if parsed.scheme == "https" and allowed else ""

    def _find_by_source_url(self, source_url: str) -> TandoorResult | None:
        try:
            response = self._request(
                "GET", "/api/recipe/", params={"query": source_url}, timeout=20
            )
            if response.status_code >= 400:
                return None
            payload = response.json()
            results = payload.get("results", []) if isinstance(payload, dict) else payload
            for item in results:
                if isinstance(item, dict) and item.get("source_url") == source_url and item.get("id"):
                    return TandoorResult(
                        recipe_id=int(item["id"]),
                        recipe_name=str(item.get("name") or "Imported recipe")[:256],
                        warnings=["Recovered a recipe created before the connection was interrupted."],
                    )
        except Exception:
            logger.exception("Could not reconcile a possibly-created Tandoor recipe")
        return None

    def _ensure_keyword_id(self, label: str, *, retry_conflict: bool = True) -> int:
        response = self._request(
            "GET", "/api/keyword/", params={"search": label}, timeout=30
        )
        if response.status_code >= 400:
            raise ExternalServiceError(
                "Tandoor",
                "Tandoor could not search recipe tags.",
                detail=f"HTTP {response.status_code}",
            )
        payload = response.json()
        results = payload.get("results", []) if isinstance(payload, dict) else payload
        for item in results:
            if not isinstance(item, dict):
                continue
            existing = item.get("label") or item.get("name") or ""
            if str(existing).casefold() == label.casefold() and item.get("id"):
                return int(item["id"])

        response = self._request(
            "POST",
            "/api/keyword/",
            json_data={"name": label, "label": label},
            timeout=30,
        )
        if response.status_code == 409 and retry_conflict:
            return self._ensure_keyword_id(label, retry_conflict=False)
        if response.status_code >= 400:
            raise ExternalServiceError(
                "Tandoor",
                "Tandoor could not create a recipe tag.",
                detail=f"HTTP {response.status_code}",
            )
        return int(self._response_json(response, "creating a tag")["id"])

    def _apply_keywords(self, recipe_id: int, labels: list[str]) -> None:
        ids = list(dict.fromkeys(self._ensure_keyword_id(label) for label in labels if label))
        if not ids:
            return
        response = self._request(
            "PATCH",
            f"/api/recipe/{recipe_id}/",
            json_data={"keywords": ids},
            timeout=30,
        )
        if response.status_code >= 400:
            raise ExternalServiceError(
                "Tandoor",
                "Tandoor created the recipe but could not attach its tags.",
                detail=f"HTTP {response.status_code}",
            )

    def _apply_thumbnail(self, recipe_id: int, thumbnail_url: str) -> None:
        safe_url = self._safe_thumbnail(thumbnail_url)
        if not safe_url:
            return
        response = self._request(
            "PATCH",
            f"/api/recipe/{recipe_id}/",
            json_data={"image_url": safe_url},
            timeout=30,
        )
        if response.status_code >= 400:
            raise ExternalServiceError(
                "Tandoor",
                "Tandoor created the recipe but could not attach its thumbnail.",
                detail=f"HTTP {response.status_code}",
            )

    def create_recipe(
        self,
        recipe: RecipeData,
        source_url: str,
        meta: dict[str, Any],
    ) -> TandoorResult:
        name = clamp_recipe_name(recipe.title_original, recipe.title_en)
        ingredient_text = "\n".join(f"• {item}" for item in recipe.ingredients_en)
        steps = [
            {
                "name": "Ingredients",
                "instruction": ingredient_text,
                "ingredients": [],
                "show_ingredients_table": False,
            }
        ]
        steps.extend(
            {
                "instruction": instruction,
                "ingredients": [],
                "show_ingredients_table": False,
            }
            for instruction in recipe.steps_en
        )
        description_parts = [recipe.description_en]
        if recipe.servings:
            description_parts.append(f"Servings: {recipe.servings}")
        if recipe.source_language:
            description_parts.append(f"Source language: {recipe.source_language}")
        payload: dict[str, Any] = {
            "name": name,
            "description": "\n\n".join(part for part in description_parts if part),
            "source_url": source_url,
            "steps": steps,
        }
        if self.settings.tandoor_cookbook_id:
            try:
                payload["cookbook"] = int(self.settings.tandoor_cookbook_id)
            except ValueError:
                logger.warning("Ignoring invalid TANDOOR_COOKBOOK_ID")

        try:
            response = self._request(
                "POST", "/api/recipe/", json_data=payload, timeout=60
            )
        except ExternalServiceError as exc:
            if exc.code != "tandoor_transport_error":
                raise
            recovered = self._find_by_source_url(source_url)
            if recovered:
                return recovered
            raise ExternalServiceError(
                "Tandoor",
                "Tandoor did not confirm whether the recipe was created. Check Tandoor before retrying.",
                detail=exc.detail or str(exc),
                code="tandoor_create_uncertain",
            ) from exc
        if response.status_code >= 400:
            raise ExternalServiceError(
                "Tandoor",
                "Tandoor rejected the recipe data.",
                detail=f"HTTP {response.status_code}: {response.text[:500]}",
                retryable=response.status_code >= 500,
            )
        created = self._response_json(response, "creating the recipe")
        try:
            recipe_id = int(created["id"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ExternalServiceError(
                "Tandoor",
                "Tandoor created a recipe but did not return its ID.",
                detail=str(exc),
            ) from exc

        warnings: list[str] = []
        try:
            self._apply_thumbnail(recipe_id, pick_thumbnail(meta))
        except ExternalServiceError as exc:
            logger.warning("Thumbnail update failed for recipe %s: %s", recipe_id, exc.detail)
            warnings.append("The recipe thumbnail could not be attached.")

        uploader = str(meta.get("uploader") or meta.get("channel") or "").strip()
        labels = ["YouTube"]
        if uploader:
            labels.append(f"Creator:{uploader}"[:60])
        labels.extend(recipe.tags[: self.settings.max_tags])
        labels = list(dict.fromkeys(label.strip()[:60] for label in labels if label.strip()))
        try:
            self._apply_keywords(recipe_id, labels)
        except ExternalServiceError as exc:
            logger.warning("Keyword update failed for recipe %s: %s", recipe_id, exc.detail)
            warnings.append("Some recipe tags could not be attached.")

        return TandoorResult(recipe_id=recipe_id, recipe_name=name, warnings=warnings)
