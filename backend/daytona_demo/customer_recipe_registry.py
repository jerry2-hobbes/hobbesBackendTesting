"""Registry for customer demo recipes."""

from __future__ import annotations

from typing import Any, Callable

from .customer_recipe import CustomerDemoRecipe

HOBBES_RECIPE_ID = "hobbes"


class CustomerDemoRecipeNotFoundError(ValueError):
    """Raised when a customer demo recipe id is not registered."""


RecipeBuilder = Callable[..., CustomerDemoRecipe]


def _build_hobbes_recipe(**kwargs: Any) -> CustomerDemoRecipe:
    from .hobbes_recipe import build_hobbes_customer_demo_recipe

    return build_hobbes_customer_demo_recipe(**kwargs)


_RECIPE_BUILDERS: dict[str, RecipeBuilder] = {
    HOBBES_RECIPE_ID: _build_hobbes_recipe,
}


def list_customer_demo_recipe_ids() -> tuple[str, ...]:
    """Return registered customer demo recipe ids."""

    return tuple(sorted(_RECIPE_BUILDERS))


def get_customer_demo_recipe(recipe_id: str, **kwargs: Any) -> CustomerDemoRecipe:
    """Resolve a recipe id into a typed customer demo recipe."""

    normalized_recipe_id = _normalize_recipe_id(recipe_id)
    builder = _RECIPE_BUILDERS.get(normalized_recipe_id)
    if builder is None:
        known = ", ".join(list_customer_demo_recipe_ids()) or "none"
        raise CustomerDemoRecipeNotFoundError(
            f"Unknown customer demo recipe '{recipe_id}'. Registered recipes: {known}."
        )
    return builder(**kwargs)


def build_customer_demo_recipe_launch_plan(
    *,
    recipe_id: str,
    organization_id: str,
    github_token: str | None = None,
    **recipe_kwargs: Any,
) -> dict[str, Any]:
    """Resolve a registered recipe and convert it into the Daytona launch contract."""

    from .hobbes_recipe import build_customer_demo_launch_plan

    recipe = get_customer_demo_recipe(recipe_id, **recipe_kwargs)
    return build_customer_demo_launch_plan(
        recipe=recipe,
        organization_id=organization_id,
        github_token=github_token,
    )


def _normalize_recipe_id(recipe_id: str) -> str:
    normalized = recipe_id.strip().lower()
    if not normalized:
        raise CustomerDemoRecipeNotFoundError("Customer demo recipe id is required.")
    return normalized
