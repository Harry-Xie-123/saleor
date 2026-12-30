import graphene
from graphene import relay

from ....product import models
from ...core import ResolveInfo
from ...core.context import ChannelContext
from ...core.descriptions import ADDED_IN_324
from ...core.doc_category import DOC_CATEGORY_PRODUCTS
from ...core.types import NonNullList
from ...core.types.context import ChannelContextType
from ..dataloaders import ProductVariantByIdLoader
from ..dataloaders.bundles import BundleItemsByOptionIdLoader


class ProductVariantBundleItem(ChannelContextType[models.ProductVariantBundleItem]):
    id = graphene.GlobalID(required=True, description="The ID of the bundle item.")
    variant = graphene.Field(
        "saleor.graphql.product.types.ProductVariant",
        required=True,
        description="The product variant supplied when the item is chosen.",
    )
    quantity = graphene.Int(
        required=True,
        description="The quantity of the variant included in a single bundle.",
    )

    class Meta:
        default_resolver = ChannelContextType.resolver_with_context
        description = (
            "Represents an item that can be chosen for the option of a bundle."
            + ADDED_IN_324
        )
        doc_category = DOC_CATEGORY_PRODUCTS
        interfaces = [relay.Node]
        model = models.ProductVariantBundleItem

    @staticmethod
    def resolve_variant(
        root: ChannelContext[models.ProductVariantBundleItem], info: ResolveInfo
    ):
        return (
            ProductVariantByIdLoader(info.context)
            .load(root.node.variant_id)
            .then(
                lambda variant: ChannelContext(
                    node=variant, channel_slug=root.channel_slug
                )
            )
        )


class ProductVariantBundleOption(ChannelContextType[models.ProductVariantBundleOption]):
    id = graphene.GlobalID(required=True, description="The ID of the bundle option.")
    name = graphene.String(required=True, description="The name of the option.")
    is_required = graphene.Boolean(
        required=True,
        description="Determines if an item needs to be chosen to purchase the bundle.",
    )
    items = NonNullList(
        ProductVariantBundleItem,
        required=True,
        description="List of items, from which a single one can be chosen.",
    )

    class Meta:
        default_resolver = ChannelContextType.resolver_with_context
        description = (
            "Represents a choice made by the customer when purchasing a bundle."
            + ADDED_IN_324
        )
        doc_category = DOC_CATEGORY_PRODUCTS
        interfaces = [relay.Node]
        model = models.ProductVariantBundleOption

    @staticmethod
    def resolve_items(
        root: ChannelContext[models.ProductVariantBundleOption], info: ResolveInfo
    ):
        return (
            BundleItemsByOptionIdLoader(info.context)
            .load(root.node.pk)
            .then(
                lambda items: [
                    ChannelContext(node=item, channel_slug=root.channel_slug)
                    for item in items
                ]
            )
        )
