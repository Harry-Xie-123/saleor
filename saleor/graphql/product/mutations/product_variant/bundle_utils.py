from collections.abc import Iterable, Sequence
from typing import Any

import graphene
from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef
from graphql import GraphQLError

from .....product import models
from .....product.error_codes import ProductErrorCode
from .....product.lock_objects import product_variant_qs_select_for_update
from ....core.descriptions import ADDED_IN_324
from ....core.doc_category import DOC_CATEGORY_PRODUCTS
from ....core.types import BaseInputObjectType
from ....core.utils import from_global_id_or_error


class ProductVariantBundleItemInput(BaseInputObjectType):
    variant_id = graphene.ID(
        required=True,
        description="ID of the product variant supplied when the item is chosen.",
    )
    quantity = graphene.Int(
        default_value=1,
        description="The quantity of the variant included in a single bundle.",
    )

    class Meta:
        description = "The item that can be chosen for a bundle option." + ADDED_IN_324
        doc_category = DOC_CATEGORY_PRODUCTS


def clean_name(name: str | None) -> str:
    name = (name or "").strip()
    if not name:
        raise ValidationError(
            {
                "name": ValidationError(
                    "The name can't be blank.", code=ProductErrorCode.REQUIRED.value
                )
            }
        )
    max_length = models.ProductVariantBundleOption._meta.get_field("name").max_length
    if max_length and len(name) > max_length:
        raise ValidationError(
            {
                "name": ValidationError(
                    f"The name can't be longer than {max_length} characters.",
                    code=ProductErrorCode.INVALID.value,
                )
            }
        )
    return name


def clean_quantity(quantity: int | None, field: str) -> int:
    if quantity is None or quantity < 1:
        raise ValidationError(
            {
                field: ValidationError(
                    "The quantity must be higher than 0.",
                    code=ProductErrorCode.INVALID.value,
                )
            }
        )
    return quantity


def clean_ids(global_ids: Iterable[str], object_type: str, field: str) -> list[int]:
    """Return primary keys and make sure that none of them is repeated."""
    pks: list[int] = []
    for global_id in global_ids:
        try:
            _, pk = from_global_id_or_error(global_id, object_type, raise_error=True)
            pks.append(int(pk))
        except (GraphQLError, ValueError) as e:
            raise ValidationError(
                {
                    field: ValidationError(
                        f"Invalid ID: {global_id}.",
                        code=ProductErrorCode.GRAPHQL_ERROR.value,
                    )
                }
            ) from e
    if len(set(pks)) != len(pks):
        raise ValidationError(
            {
                field: ValidationError(
                    "The same ID can't be provided more than once.",
                    code=ProductErrorCode.DUPLICATED_INPUT_ITEM.value,
                )
            }
        )
    return pks


def clean_items(items: Sequence[dict[str, Any]], field: str) -> dict[int, int]:
    """Return quantities of the components, by the ID of the product variant."""
    variant_ids = clean_ids(
        [item["variant_id"] for item in items], "ProductVariant", field
    )
    quantities = [clean_quantity(item.get("quantity", 1), field) for item in items]
    return dict(zip(variant_ids, quantities, strict=True))


def lock_variants(
    bundle_variant_id: int, component_ids: Iterable[int]
) -> dict[int, models.ProductVariant]:
    """Lock the bundle and its new components.

    Prevents a concurrent request from using the bundle as a component of another one,
    or from adding options to any of the components.
    """
    variants = product_variant_qs_select_for_update().filter(
        pk__in={bundle_variant_id, *component_ids}
    )
    return {
        variant.pk: variant
        for variant in variants.select_related("product__product_type")
    }


def validate_bundle_variant(variant: models.ProductVariant):
    message = None
    if variant.is_gift_card():
        message = "A gift card can't be a bundle."
    elif variant.is_preorder_active():
        message = "A variant in preorder can't be a bundle."
    elif models.ProductVariantBundleItem.objects.filter(variant=variant).exists():
        message = "The variant is a component of another bundle."
    if message:
        raise ValidationError(
            {
                "variant_id": ValidationError(
                    message, code=ProductErrorCode.INVALID.value
                )
            }
        )


def validate_components(
    bundle_variant_id: int,
    component_ids: Iterable[int],
    variants: dict[int, models.ProductVariant],
    field: str,
):
    component_ids = set(component_ids)
    missing_ids = component_ids - variants.keys()
    if missing_ids:
        raise _components_error(
            "Product variants don't exist.",
            ProductErrorCode.NOT_FOUND,
            missing_ids,
            field,
        )

    nested_bundle_ids = models.ProductVariant.objects.filter(
        Exists(
            models.ProductVariantBundleOption.objects.filter(variant_id=OuterRef("pk"))
        ),
        pk__in=component_ids,
    ).values_list("pk", flat=True)
    invalid_ids = {bundle_variant_id, *nested_bundle_ids} & component_ids
    if invalid_ids:
        raise _components_error(
            "A bundle can't be a component of a bundle.",
            ProductErrorCode.INVALID,
            invalid_ids,
            field,
        )

    invalid_ids = {
        pk
        for pk in component_ids
        if variants[pk].is_gift_card() or variants[pk].is_preorder_active()
    }
    if invalid_ids:
        raise _components_error(
            "A gift card or a variant in preorder can't be a component of a bundle.",
            ProductErrorCode.INVALID,
            invalid_ids,
            field,
        )


def _components_error(
    message: str, code: ProductErrorCode, variant_ids: Iterable[int], field: str
) -> ValidationError:
    global_ids = [
        graphene.Node.to_global_id("ProductVariant", variant_id)
        for variant_id in sorted(variant_ids)
    ]
    return ValidationError(
        {
            field: ValidationError(
                f"{message} Invalid IDs: {', '.join(global_ids)}.", code=code.value
            )
        }
    )
