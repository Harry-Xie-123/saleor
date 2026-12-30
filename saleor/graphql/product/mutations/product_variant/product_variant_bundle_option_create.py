import graphene
from django.core.exceptions import ValidationError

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
    clean_items,
    clean_name,
    lock_variants,
    validate_bundle_variant,
    validate_components,
)


class ProductVariantBundleOptionCreateInput(BaseInputObjectType):
    name = graphene.String(required=True, description="The name of the option.")
    is_required = graphene.Boolean(
        default_value=True,
        description="Determines if an item needs to be chosen to purchase the bundle.",
    )
    items = NonNullList(
        ProductVariantBundleItemInput,
        required=True,
        description="List of items, from which a single one can be chosen.",
    )

    class Meta:
        description = "Fields required to create a bundle option." + ADDED_IN_324
        doc_category = DOC_CATEGORY_PRODUCTS


class ProductVariantBundleOptionCreate(BaseMutation):
    option = graphene.Field(
        ProductVariantBundleOption, description="The created bundle option."
    )
    product_variant = graphene.Field(
        ProductVariant, description="The product variant that is a bundle."
    )

    class Arguments:
        variant_id = graphene.ID(
            required=True,
            description="ID of the product variant that the option is added to.",
        )
        input = ProductVariantBundleOptionCreateInput(
            required=True, description="Fields required to create a bundle option."
        )

    class Meta:
        description = (
            "Adds an option to a product variant. A variant with at least one option "
            "is a bundle." + ADDED_IN_324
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
        cls, _root, info: ResolveInfo, /, *, variant_id: str, input
    ):
        variant = cls.get_node_or_error(
            info, variant_id, field="variant_id", only_type=ProductVariant
        )
        name = clean_name(input["name"])
        if not input["items"]:
            raise ValidationError(
                {
                    "items": ValidationError(
                        "At least one item is required.",
                        code=ProductErrorCode.REQUIRED.value,
                    )
                }
            )
        quantities = clean_items(input["items"], "items")
        # explicit `null` means the default value
        is_required = input.get("is_required") is not False

        with traced_atomic_transaction():
            variants = lock_variants(variant.pk, quantities.keys())
            validate_bundle_variant(variants[variant.pk])
            validate_components(variant.pk, quantities.keys(), variants, "items")
            option = models.ProductVariantBundleOption.objects.create(
                variant=variant, name=name, is_required=is_required
            )
            models.ProductVariantBundleItem.objects.bulk_create(
                models.ProductVariantBundleItem(
                    option=option, variant_id=component_id, quantity=quantity
                )
                for component_id, quantity in quantities.items()
            )

        manager = get_plugin_manager_promise(info.context).get()
        cls.call_event(manager.product_variant_updated, variant)
        return cls(
            option=ChannelContext(node=option, channel_slug=None),
            product_variant=ChannelContext(node=variant, channel_slug=None),
        )
