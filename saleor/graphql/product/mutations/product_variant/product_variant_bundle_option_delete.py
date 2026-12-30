import graphene

from .....core.tracing import traced_atomic_transaction
from .....permission.enums import ProductPermissions
from .....product import models
from .....webhook.event_types import WebhookEventAsyncType
from ....core import ResolveInfo
from ....core.context import ChannelContext
from ....core.descriptions import ADDED_IN_324
from ....core.doc_category import DOC_CATEGORY_PRODUCTS
from ....core.mutations import BaseMutation
from ....core.types import ProductError
from ....core.utils import WebhookEventInfo
from ....plugins.dataloaders import get_plugin_manager_promise
from ...types import ProductVariant
from ...types.bundles import ProductVariantBundleOption
from .bundle_utils import lock_variants


class ProductVariantBundleOptionDelete(BaseMutation):
    option = graphene.Field(
        ProductVariantBundleOption, description="The deleted bundle option."
    )
    product_variant = graphene.Field(
        ProductVariant, description="The product variant that the option belonged to."
    )

    class Arguments:
        id = graphene.ID(
            required=True, description="ID of the bundle option to delete."
        )

    class Meta:
        description = (
            "Deletes an option of a bundle. A variant without options is no longer a "
            "bundle. Orders that were already placed are not affected." + ADDED_IN_324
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
        cls, _root, info: ResolveInfo, /, *, id: str
    ):
        option = cls.get_node_or_error(
            info,
            id,
            only_type=ProductVariantBundleOption,
            qs=models.ProductVariantBundleOption.objects.select_related("variant"),
        )
        option_pk = option.pk
        with traced_atomic_transaction():
            lock_variants(option.variant_id, [])
            option.delete()
        # keep the ID in the response
        option.pk = option_pk

        manager = get_plugin_manager_promise(info.context).get()
        cls.call_event(manager.product_variant_updated, option.variant)
        return cls(
            option=ChannelContext(node=option, channel_slug=None),
            product_variant=ChannelContext(node=option.variant, channel_slug=None),
        )
