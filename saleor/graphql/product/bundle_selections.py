from collections.abc import Iterable
from enum import Enum
from typing import Any, NamedTuple

import graphene
from django.core.exceptions import ValidationError
from graphql import GraphQLError

from ...checkout.bundles import BundleInfo, fetch_bundle_options, resolve_bundle
from ..core.descriptions import ADDED_IN_324
from ..core.doc_category import DOC_CATEGORY_PRODUCTS
from ..core.types import BaseInputObjectType
from ..core.utils import from_global_id_or_error


class BundleSelectionInput(BaseInputObjectType):
    option_id = graphene.ID(required=True, description="ID of the bundle option.")
    item_id = graphene.ID(
        required=True, description="ID of the item chosen for the option."
    )

    class Meta:
        description = "The item chosen for a single option of a bundle." + ADDED_IN_324
        doc_category = DOC_CATEGORY_PRODUCTS


class BundleErrorCodes(NamedTuple):
    """Error codes of the mutation that accepts the bundle selections."""

    selection_required: Enum
    invalid_selection: Enum
    unavailable_component: Enum


def bundle_error(message: str, code: Enum, variant_ids: Iterable[int]):
    return ValidationError(
        {
            "bundle_selections": ValidationError(
                message,
                code=code.value,
                params={
                    "variants": [
                        graphene.Node.to_global_id("ProductVariant", variant_id)
                        for variant_id in variant_ids
                    ]
                },
            )
        }
    )


def resolve_bundles_from_input(
    lines: list[dict[str, Any]], channel_id: int, error_codes: BundleErrorCodes
) -> list[BundleInfo | None]:
    """Return the validated bundle for each input line, `None` for other products."""
    variant_ids = {
        index: int(graphene.Node.from_global_id(line["variant_id"])[1])
        for index, line in enumerate(lines)
        if line.get("variant_id")
    }
    options_map = fetch_bundle_options(variant_ids.values())

    bundles: list[BundleInfo | None] = []
    for index, line in enumerate(lines):
        selections = line.get("bundle_selections") or []
        variant_id = variant_ids.get(index)
        if variant_id is None:
            if selections:
                raise bundle_error(
                    "The choices of the existing line can't be changed. Use "
                    "`variantId` instead of `lineId` to point to the line by its "
                    "choices.",
                    error_codes.invalid_selection,
                    [],
                )
            bundles.append(None)
            continue

        options = options_map.get(variant_id)
        if options is None:
            if selections:
                raise bundle_error(
                    "The variant is not a bundle.",
                    error_codes.invalid_selection,
                    [variant_id],
                )
            bundles.append(None)
            continue

        chosen_items = _get_chosen_items(selections, variant_id, error_codes)
        missing_options = [
            option.name
            for option in options
            if option.is_required and option.pk not in chosen_items
        ]
        bundle = resolve_bundle(options, chosen_items, channel_id)
        if len(bundle.components) != len(chosen_items):
            raise bundle_error(
                "The chosen option or item doesn't belong to the bundle.",
                error_codes.invalid_selection,
                [variant_id],
            )
        if missing_options:
            raise bundle_error(
                f"Choose an item for: {', '.join(missing_options)}.",
                error_codes.selection_required,
                [variant_id],
            )
        validate_components_are_sellable(bundle, error_codes)
        bundles.append(bundle)
    return bundles


def _get_chosen_items(
    selections: list[dict[str, str]], variant_id: int, error_codes: BundleErrorCodes
) -> dict[int, int]:
    chosen_items: dict[int, int] = {}
    for selection in selections:
        try:
            _, option_id = from_global_id_or_error(
                selection["option_id"], "ProductVariantBundleOption", raise_error=True
            )
            _, item_id = from_global_id_or_error(
                selection["item_id"], "ProductVariantBundleItem", raise_error=True
            )
            option_pk, item_pk = int(option_id), int(item_id)
        except (GraphQLError, ValueError) as e:
            raise bundle_error(
                "The chosen option or item doesn't exist.",
                error_codes.invalid_selection,
                [variant_id],
            ) from e
        if option_pk in chosen_items:
            raise bundle_error(
                "Only one item can be chosen for each option.",
                error_codes.invalid_selection,
                [variant_id],
            )
        chosen_items[option_pk] = item_pk
    return chosen_items


def validate_components_are_sellable(bundle: BundleInfo, error_codes: BundleErrorCodes):
    not_sellable = {
        component.variant.pk
        for component in bundle.components
        if not component.is_sellable
    }
    if not_sellable:
        raise bundle_error(
            "The chosen items are not available in the channel.",
            error_codes.unavailable_component,
            sorted(not_sellable),
        )
