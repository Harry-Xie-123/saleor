from typing import Any

import graphene
from django.core.exceptions import ValidationError

from .....checkout.bundles import expire_prices_of_checkouts_with_bundle_items
from .....core.tracing import traced_atomic_transaction
from .....permission.enums import ProductPermissions
from .....product import models
from .....product.error_codes import ProductErrorCode
from .....webhook.event_types import WebhookEventAsyncType
from ....core import ResolveInfo
from ....core.context import ChannelContext
from ....core.descriptions import ADDED_IN_324
from ....core.doc_category import DOC_CATEGORY_PRODUCTS
from ....core.mutations import BaseMutation
from ....core.types import BaseInputObjectType, NonNullList, ProductError
from ....core.utils import WebhookEventInfo
from ....plugins.dataloaders import get_plugin_manager_promise
from ...types import ProductVariant
from ...types.bundles import ProductVariantBundleOption
from .bundle_utils import (
    ProductVariantBundleItemInput,
    clean_ids,
    clean_items,
    clean_name,
    clean_quantity,
    lock_variants,
    validate_components,
)


class ProductVariantBundleItemUpdateInput(BaseInputObjectType):
    id = graphene.ID(required=True, description="ID of the bundle item to update.")
    quantity = graphene.Int(
        required=True,
        description="The quantity of the variant included in a single bundle.",
    )

    class Meta:
        description = "Fields required to update a bundle item." + ADDED_IN_324
        doc_category = DOC_CATEGORY_PRODUCTS


class ProductVariantBundleOptionUpdateInput(BaseInputObjectType):
    name = graphene.String(description="The name of the option.")
    is_required = graphene.Boolean(
        description="Determines if an item needs to be chosen to purchase the bundle."
    )
    add_items = NonNullList(
        ProductVariantBundleItemInput, description="List of items to add."
    )
    update_items = NonNullList(
        ProductVariantBundleItemUpdateInput, description="List of items to update."
    )
    remove_items = NonNullList(
        graphene.ID, description="List of IDs of the items to remove."
    )

    class Meta:
        description = "Fields required to update a bundle option." + ADDED_IN_324
        doc_category = DOC_CATEGORY_PRODUCTS


class ProductVariantBundleOptionUpdate(BaseMutation):
    option = graphene.Field(
        ProductVariantBundleOption, description="The updated bundle option."
    )
    product_variant = graphene.Field(
        ProductVariant, description="The product variant that is a bundle."
    )

    class Arguments:
        id = graphene.ID(
            required=True, description="ID of the bundle option to update."
        )
        input = ProductVariantBundleOptionUpdateInput(
            required=True, description="Fields required to update a bundle option."
        )

    class Meta:
        description = (
            "Updates an option of a bundle. Orders that were already placed are not "
            "affected." + ADDED_IN_324
        )
        doc_category = DOC_CATEGORY_PRODUCTS
        permissions = (ProductPermissions.MANAGE_PRODUCTS,)
        error_type_class = ProductError
        webhook_events_info = [
            WebhookEventInfo(
                type=WebhookEventAsyncType.PRODUCT_VARIANT_UPDATED,
                description="A product variant was updated.",
            )
        ]

    @classmethod
    def perform_mutation(  # type: ignore[override]
        cls, _root, info: ResolveInfo, /, *, id: str, input
    ):
        option = cls.get_node_or_error(
            info,
            id,
            only_type=ProductVariantBundleOption,
            qs=models.ProductVariantBundleOption.objects.select_related("variant"),
        )
        # explicit `null` leaves the field unchanged
        if input.get("name") is not None:
            option.name = clean_name(input["name"])
        if input.get("is_required") is not None:
            option.is_required = input["is_required"]
        quantities_to_add = clean_items(input.get("add_items") or [], "add_items")
        quantities_to_update = cls.clean_items_to_update(
            input.get("update_items") or []
        )
        ids_to_remove = clean_ids(
            input.get("remove_items") or [], "ProductVariantBundleItem", "remove_items"
        )

        with traced_atomic_transaction():
            variants = lock_variants(option.variant_id, quantities_to_add.keys())
            cls.update_items(
                option, variants, quantities_to_add, quantities_to_update, ids_to_remove
            )
            option.save(update_fields=["name", "is_required"])

        manager = get_plugin_manager_promise(info.context).get()
        cls.call_event(manager.product_variant_updated, option.variant)
        return cls(
            option=ChannelContext(node=option, channel_slug=None),
            product_variant=ChannelContext(node=option.variant, channel_slug=None),
        )

    @staticmethod
    def clean_items_to_update(items: list[dict[str, Any]]) -> dict[int, int]:
        item_ids = clean_ids(
            [item["id"] for item in items], "ProductVariantBundleItem", "update_items"
        )
        quantities = [
            clean_quantity(item["quantity"], "update_items") for item in items
        ]
        return dict(zip(item_ids, quantities, strict=True))

    @classmethod
    def update_items(
        cls,
        option: models.ProductVariantBundleOption,
        variants: dict[int, models.ProductVariant],
        quantities_to_add: dict[int, int],
        quantities_to_update: dict[int, int],
        ids_to_remove: list[int],
    ):
        items = {item.pk: item for item in option.items.all()}
        for field, item_ids in [
            ("update_items", quantities_to_update.keys()),
            ("remove_items", ids_to_remove),
        ]:
            if not items.keys() >= set(item_ids):
                raise ValidationError(
                    {
                        field: ValidationError(
                            "The items don't belong to the option.",
                            code=ProductErrorCode.NOT_FOUND.value,
                        )
                    }
                )
        if quantities_to_update.keys() & set(ids_to_remove):
            raise ValidationError(
                {
                    "update_items": ValidationError(
                        "The same item can't be updated and removed.",
                        code=ProductErrorCode.DUPLICATED_INPUT_ITEM.value,
                    )
                }
            )

        remaining_items = [
            item for pk, item in items.items() if pk not in ids_to_remove
        ]
        if not remaining_items and not quantities_to_add:
            raise ValidationError(
                {
                    "remove_items": ValidationError(
                        "At least one item is required.",
                        code=ProductErrorCode.REQUIRED.value,
                    )
                }
            )
        if quantities_to_add.keys() & {item.variant_id for item in remaining_items}:
            raise ValidationError(
                {
                    "add_items": ValidationError(
                        "The option already contains the variant.",
                        code=ProductErrorCode.DUPLICATED_INPUT_ITEM.value,
                    )
                }
            )
        validate_components(
            option.variant_id, quantities_to_add.keys(), variants, "add_items"
        )

        option.items.filter(pk__in=ids_to_remove).delete()
        items_to_update = [items[pk] for pk in quantities_to_update]
        for item in items_to_update:
            item.quantity = quantities_to_update[item.pk]
        models.ProductVariantBundleItem.objects.bulk_update(
            items_to_update, ["quantity"]
        )
        expire_prices_of_checkouts_with_bundle_items(quantities_to_update.keys())
        models.ProductVariantBundleItem.objects.bulk_create(
            models.ProductVariantBundleItem(
                option=option, variant_id=component_id, quantity=quantity
            )
            for component_id, quantity in quantities_to_add.items()
        )
