from collections import defaultdict

import graphene
from django.core.exceptions import ValidationError

from ....account.models import User
from ....app.models import App
from ....checkout.bundles import BundleInfo
from ....core.exceptions import InsufficientStock
from ....core.taxes import TaxError
from ....core.tracing import traced_atomic_transaction
from ....order import events
from ....order import models as order_models
from ....order.bundles import (
    find_lines_with_choices,
    get_bundle_choices,
    get_components_by_line,
)
from ....order.error_codes import OrderErrorCode
from ....order.fetch import OrderLineInfo, fetch_order_lines
from ....order.lock_objects import order_qs_select_for_update
from ....order.search import update_order_search_vector
from ....order.utils import (
    add_variant_to_order,
    invalidate_order_prices,
    recalculate_order_weight,
)
from ....permission.enums import OrderPermissions
from ....plugins.manager import PluginsManager
from ....product import models as product_models
from ....site.models import SiteSettings
from ...app.dataloaders import get_app_promise
from ...core import ResolveInfo
from ...core.context import SyncWebhookControlContext
from ...core.doc_category import DOC_CATEGORY_ORDERS
from ...core.mutations import BaseMutation
from ...core.types import NonNullList, OrderError
from ...plugins.dataloaders import get_plugin_manager_promise
from ...product.bundle_selections import resolve_bundles_from_input
from ...product.types import ProductVariant
from ...site.dataloaders import get_site_promise
from ..types import Order, OrderLine
from ..utils import (
    ORDER_BUNDLE_ERROR_CODES,
    OrderLineData,
    validate_product_is_published_in_channel,
    validate_variant_channel_listings,
)
from .draft_order_create import OrderLineCreateInput
from .utils import (
    EditableOrderValidationMixin,
    VariantData,
    call_event_by_order_status,
    get_variant_rule_info_map,
)


class OrderLinesCreate(EditableOrderValidationMixin, BaseMutation):
    order = graphene.Field(Order, description="Related order.")
    order_lines = NonNullList(OrderLine, description="List of added order lines.")

    class Arguments:
        id = graphene.ID(
            required=True, description="ID of the order to add the lines to."
        )
        input = NonNullList(
            OrderLineCreateInput,
            required=True,
            description="Fields required to add order lines.",
        )

    class Meta:
        description = "Creates order lines for an order."
        doc_category = DOC_CATEGORY_ORDERS
        permissions = (OrderPermissions.MANAGE_ORDERS,)
        error_type_class = OrderError
        error_type_field = "order_errors"
        errors_mapping = {"lines": "input", "channel": "input"}

    @classmethod
    def validate_lines(
        cls,
        info: ResolveInfo,
        data: list,
        existing_lines_info: list[OrderLineInfo],
        variant_rule_map: dict[str, VariantData],
        bundles: list[BundleInfo | None],
    ):
        grouped_lines_data: list[OrderLineData] = []
        lines_data_map: dict[tuple, OrderLineData] = defaultdict(OrderLineData)

        existing_lines = [line_info.line for line_info in existing_lines_info]
        existing_components = get_components_by_line(existing_lines)

        invalid_ids = []
        for input_line, bundle in zip(data, bundles, strict=True):
            variant_id: str = input_line["variant_id"]
            force_new_line = input_line["force_new_line"]
            variant_rule_data = variant_rule_map[variant_id]
            variant = variant_rule_data.variant
            quantity = input_line["quantity"]

            custom_price = input_line.get("price")
            if quantity > 0:
                choices = get_bundle_choices(bundle)
                matching_lines = find_lines_with_choices(
                    existing_lines, existing_components, variant.pk, choices
                )
                if force_new_line or len(matching_lines) > 1:
                    grouped_lines_data.append(
                        OrderLineData(
                            variant_id=str(variant.id),
                            variant=variant,
                            quantity=quantity,
                            price_override=custom_price,
                            rules_info=variant_rule_data.rules_info,
                            bundle=bundle,
                        )
                    )
                else:
                    line_data = lines_data_map[(variant.id, choices)]
                    if matching_lines:
                        line_data.line_id = str(matching_lines[0].id)
                    else:
                        line_data.variant_id = str(variant.id)

                    line_data.variant = variant
                    line_data.quantity += quantity
                    line_data.price_override = custom_price
                    line_data.rules_info = variant_rule_data.rules_info
                    line_data.bundle = bundle
            else:
                invalid_ids.append(variant_id)
        if invalid_ids:
            raise ValidationError(
                {
                    "quantity": ValidationError(
                        "Variants quantity must be greater than 0.",
                        code=OrderErrorCode.ZERO_QUANTITY.value,
                        params={"variants": invalid_ids},
                    ),
                }
            )

        grouped_lines_data += list(lines_data_map.values())
        return grouped_lines_data

    @classmethod
    def validate_variants(
        cls, order: order_models.Order, variants: list[product_models.ProductVariant]
    ):
        try:
            channel = order.channel
            validate_product_is_published_in_channel(variants, channel)
            validate_variant_channel_listings(variants, channel)
        except ValidationError as e:
            cls.remap_error_fields(e, cls._meta.errors_mapping)
            raise ValidationError(e) from e

    @staticmethod
    def add_lines_to_order(
        order: order_models.Order,
        lines_data: list[OrderLineData],
        user: User | None,
        app: App | None,
        manager: PluginsManager,
        site_settings: SiteSettings,
    ):
        added_lines: list[order_models.OrderLine] = []
        try:
            for line_data in lines_data:
                line = add_variant_to_order(
                    order,
                    line_data,
                    user,
                    app,
                    manager,
                    site_settings,
                    allocate_stock=order.is_unconfirmed(),
                )
                added_lines.append(line)
        except TaxError as e:
            raise ValidationError(
                f"Unable to calculate taxes - {str(e)}",
                code=OrderErrorCode.TAX_ERROR.value,
            ) from e
        except InsufficientStock as e:
            raise ValidationError(
                "Cannot add lines because of insufficient stock.",
                code=OrderErrorCode.INSUFFICIENT_STOCK.value,
            ) from e
        return added_lines

    @classmethod
    def perform_mutation(  # type: ignore[override]
        cls, _root, info: ResolveInfo, /, *, id: str, input
    ):
        order = cls.get_node_or_error(info, id, only_type=Order)
        cls.check_channel_permissions(info, [order.channel_id])
        cls.validate_order(order)
        existing_lines_info = fetch_order_lines(order)
        variant_pks = cls.get_global_ids_or_error(
            [line["variant_id"] for line in input], ProductVariant, "variant_id"
        )
        variants_rule_map = get_variant_rule_info_map(
            variant_pks, order.channel_id, order.language_code
        )

        bundles = resolve_bundles_from_input(
            input, order.channel_id, ORDER_BUNDLE_ERROR_CODES
        )

        lines_to_add = cls.validate_lines(
            info, input, existing_lines_info, variants_rule_map, bundles
        )
        variants = [line.variant for line in lines_to_add]
        cls.validate_variants(order, variants)
        app = get_app_promise(info.context).get()
        manager = get_plugin_manager_promise(info.context).get()
        site = get_site_promise(info.context).get()
        with traced_atomic_transaction():
            # Lock the order before modifying lines to ensure consistent lock
            # ordering (order -> lines) with `order.calculations.process_order_prices`
            # and prevent deadlocks.
            order_qs_select_for_update().only("pk").get(pk=order.pk)

            added_lines = cls.add_lines_to_order(
                order,
                lines_to_add,
                info.context.user,
                app,
                manager,
                site.settings,
            )

            # Create the products added event
            events.order_added_products_event(
                order=order,
                user=info.context.user,
                app=app,
                order_lines=added_lines,
            )

            invalidate_order_prices(order)
            recalculate_order_weight(order)
            update_order_search_vector(order, save=False)
            order.lines_count = order.lines.count()
            order.save(
                update_fields=[
                    "should_refresh_prices",
                    "weight",
                    "search_vector",
                    "updated_at",
                    "lines_count",
                ]
            )
            call_event_by_order_status(order, manager)

        return OrderLinesCreate(
            order=SyncWebhookControlContext(order),
            order_lines=[SyncWebhookControlContext(node=line) for line in added_lines],
        )
