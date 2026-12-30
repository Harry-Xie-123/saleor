from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import replace
from decimal import Decimal
from math import ceil
from typing import TYPE_CHECKING, NamedTuple
from uuid import UUID

from django.conf import settings

from ..core.prices import quantize_price
from ..product.models import ProductVariantChannelListing
from ..warehouse.models import Stock
from . import FulfillmentLineData, FulfillmentStatus
from .models import FulfillmentLine, OrderLine, OrderLineBundleComponent

if TYPE_CHECKING:
    from ..checkout.bundles import BundleInfo
    from ..product.models import ProductVariant
    from .fetch import OrderLineInfo


def create_bundle_component_instances(
    order_line: OrderLine, bundle: "BundleInfo"
) -> list[OrderLineBundleComponent]:
    """Return unsaved snapshots of the components chosen for the order line."""
    components = []
    for component in bundle.components:
        variant = component.variant
        listing = component.channel_listing
        components.append(
            OrderLineBundleComponent(
                order_line=order_line,
                variant=variant,
                item=component.item,
                option_name=component.option.name,
                product_name=str(variant.product),
                variant_name=str(variant),
                product_sku=variant.sku,
                quantity=component.quantity,
                currency=order_line.currency,
                unit_price_amount=(listing.price_amount if listing else None) or 0,
            )
        )
    return components


def get_components_by_line(
    lines: Iterable[OrderLine],
    database_connection_name: str = settings.DATABASE_CONNECTION_DEFAULT_NAME,
) -> dict[UUID, list[OrderLineBundleComponent]]:
    """Return stored components of each bundle, including the deleted variants."""
    components: dict[UUID, list[OrderLineBundleComponent]] = defaultdict(list)
    line_pks = [line.pk for line in lines if line.is_bundle]
    if line_pks:
        for component in (
            OrderLineBundleComponent.objects.using(database_connection_name)
            .filter(order_line_id__in=line_pks)
            .select_related("variant")
        ):
            components[component.order_line_id].append(component)
    return components


BundleChoices = frozenset[tuple[int, int]]


def get_bundle_choices(bundle: "BundleInfo | None") -> BundleChoices | None:
    """Return the identity of the choices, `None` when it is not a bundle."""
    if bundle is None:
        return None
    return frozenset(
        (component.item.pk, component.quantity) for component in bundle.components
    )


def find_lines_with_choices(
    lines: Iterable[OrderLine],
    components: Mapping[UUID, list[OrderLineBundleComponent]],
    variant_id: int,
    choices: BundleChoices | None,
) -> list[OrderLine]:
    """Return lines of the variant with exactly the same components.

    The lines whose item was deleted or changed its quantity don't match any choices.
    """
    matching_lines = []
    for line in lines:
        if line.variant_id != variant_id or line.is_bundle != (choices is not None):
            continue
        if line.is_bundle:
            line_choices = [
                (component.item_id, component.quantity)
                for component in components.get(line.pk, [])
            ]
            if set(line_choices) != choices:
                continue
        matching_lines.append(line)
    return matching_lines


def refresh_bundle_components_prices(
    lines: Iterable[OrderLine], channel_id: int
) -> dict[UUID, Decimal]:
    """Save the latest channel prices of components and return their sum per bundle.

    The component that is no longer sold in the channel keeps the previous price.
    """
    components = [
        component
        for line_components in get_components_by_line(lines).values()
        for component in line_components
    ]
    if not components:
        return defaultdict(Decimal)
    prices = dict(
        ProductVariantChannelListing.objects.filter(
            channel_id=channel_id,
            variant_id__in={component.variant_id for component in components},
            price_amount__isnull=False,
        ).values_list("variant_id", "price_amount")
    )
    prices_per_bundle: dict[UUID, Decimal] = defaultdict(Decimal)
    for component in components:
        if component.variant_id in prices:
            component.unit_price_amount = prices[component.variant_id]
        prices_per_bundle[component.order_line_id] += (
            component.unit_price_amount * component.quantity
        )
    OrderLineBundleComponent.objects.bulk_update(components, ["unit_price_amount"])
    return prices_per_bundle


def copy_bundle_components(lines_map: dict[UUID, OrderLine]):
    """Copy components of the existing lines, given by id, to the new lines."""
    components = []
    for component in OrderLineBundleComponent.objects.filter(
        order_line_id__in=lines_map.keys()
    ):
        component.order_line = lines_map[component.order_line_id]
        component.pk = None
        component.quantity_fulfilled = 0
        components.append(component)
    OrderLineBundleComponent.objects.bulk_create(components)


class ComponentDemand(NamedTuple):
    variant: "ProductVariant"
    # quantity of the component in a single bundle
    quantity: int


def get_components_demand(
    lines: Iterable[OrderLine],
    database_connection_name: str = settings.DATABASE_CONNECTION_DEFAULT_NAME,
) -> dict[UUID, list[ComponentDemand]]:
    """Return the components needed by each bundle, merged by variant.

    The components, which variant was deleted, don't have stocks and are skipped.
    """
    line_pks = [line.pk for line in lines if line.is_bundle]
    if not line_pks:
        return {}
    quantities: dict[UUID, dict[ProductVariant, int]] = {
        line_pk: defaultdict(int) for line_pk in line_pks
    }
    for component in (
        OrderLineBundleComponent.objects.using(database_connection_name)
        .filter(order_line_id__in=line_pks, variant__isnull=False)
        .select_related("variant__product__product_type")
    ):
        assert component.variant
        quantities[component.order_line_id][component.variant] += component.quantity
    return {
        line_pk: [
            ComponentDemand(variant, quantity)
            for variant, quantity in line_quantities.items()
        ]
        for line_pk, line_quantities in quantities.items()
    }


def expand_bundle_lines(
    order_lines_info: Iterable["OrderLineInfo"],
) -> list["OrderLineInfo"]:
    """Replace each bundle with the components, whose stocks it uses.

    The other lines, and the bundles that are already expanded, are left unchanged.
    """
    order_lines_info = list(order_lines_info)
    components = get_components_demand(
        line_info.line
        for line_info in order_lines_info
        if not line_info.is_bundle_component
    )
    expanded_lines = []
    for line_info in order_lines_info:
        if line_info.is_bundle_component or not line_info.line.is_bundle:
            expanded_lines.append(line_info)
            continue
        for component in components[line_info.line.pk]:
            expanded_lines.append(
                replace(
                    line_info,
                    variant=component.variant,
                    quantity=component.quantity * line_info.quantity,
                    is_bundle_component=True,
                )
            )
    return expanded_lines


def get_units_per_bundle(
    components: Iterable[OrderLineBundleComponent],
) -> int:
    """Return how many items a single bundle consists of.

    The bundle ordered without any component is fulfilled like an ordinary product.
    """
    return sum(component.quantity for component in components) or 1


def get_unfulfilled_quantity(
    order_line: OrderLine, component: OrderLineBundleComponent
) -> int:
    """Return the quantity of the component that is still to be fulfilled."""
    ordered_quantity = order_line.quantity * component.quantity
    return max(ordered_quantity - component.quantity_fulfilled, 0)


def get_unfulfilled_bundles_quantity(
    order_line: OrderLine, components: Iterable[OrderLineBundleComponent]
) -> int:
    """Return how many whole bundles can be made of the unfulfilled components."""
    quantities = [
        get_unfulfilled_quantity(order_line, component) // component.quantity
        for component in components
    ]
    return min(quantities, default=max(order_line.quantity_unfulfilled, 0))


def refresh_bundles_quantity_fulfilled(order_lines: Iterable[OrderLine]):
    """Recalculate fulfilled quantities of the bundles and of their components.

    The quantities are based on the fulfillment lines, so it has to be called after they
    are saved. The provided instances are updated as well.
    """
    bundle_lines = [line for line in order_lines if line.is_bundle]
    if not bundle_lines:
        return

    fulfilled_bundles: dict[UUID, int] = defaultdict(int)
    fulfilled_components: dict[int, int] = defaultdict(int)
    for line_id, component_id, quantity in (
        FulfillmentLine.objects.filter(
            order_line_id__in={line.pk for line in bundle_lines}
        )
        .exclude(fulfillment__status=FulfillmentStatus.CANCELED)
        .values_list("order_line_id", "bundle_component_id", "quantity")
    ):
        if component_id is None:
            fulfilled_bundles[line_id] += quantity
        else:
            fulfilled_components[component_id] += quantity

    components = get_components_by_line(bundle_lines)
    for line_id, line_components in components.items():
        for component in line_components:
            component.quantity_fulfilled = (
                fulfilled_bundles[line_id] * component.quantity
                + fulfilled_components[component.pk]
            )
    for line in bundle_lines:
        line.quantity_fulfilled = min(
            (
                component.quantity_fulfilled // component.quantity
                for component in components.get(line.pk, [])
            ),
            default=fulfilled_bundles[line.pk],
        )

    OrderLineBundleComponent.objects.bulk_update(
        [
            component
            for line_components in components.values()
            for component in line_components
        ],
        ["quantity_fulfilled"],
    )
    OrderLine.objects.bulk_update(
        {line.pk: line for line in bundle_lines}.values(), ["quantity_fulfilled"]
    )


def split_bundles_in_fulfillments(
    fulfillment_lines_data: Iterable[FulfillmentLineData],
) -> list[FulfillmentLineData]:
    """Unpack the bundles whose components are processed separately.

    The components of unpacked bundles become separate lines of the same fulfillment.
    The returned data refers to these lines.
    """
    fulfillment_lines_data = [
        line_data
        for line_data in fulfillment_lines_data
        if not line_data.bundle_component or line_data.quantity > 0
    ]
    components_quantities: dict[tuple[int, int], int] = defaultdict(int)
    bundles_to_unpack: dict[int, int] = defaultdict(int)
    lines_to_unpack: dict[int, FulfillmentLine] = {}
    for line_data in fulfillment_lines_data:
        if component := line_data.bundle_component:
            line = line_data.line
            lines_to_unpack[line.pk] = line
            components_quantities[(line.pk, component.pk)] += line_data.quantity
            bundles_to_unpack[line.pk] = max(
                bundles_to_unpack[line.pk],
                ceil(
                    components_quantities[(line.pk, component.pk)] / component.quantity
                ),
            )
    if not lines_to_unpack:
        return fulfillment_lines_data

    components = get_components_by_line(
        line.order_line for line in lines_to_unpack.values()
    )
    # the components may be added to the lines that are processed as well
    processed_lines = {
        line_data.line.pk: line_data.line for line_data in fulfillment_lines_data
    }
    unpacked_lines: dict[tuple[int, int], FulfillmentLine] = {}
    for line in lines_to_unpack.values():
        for component in components[line.order_line_id]:
            unpacked_lines[(line.pk, component.pk)] = _unpack_component(
                line, component, bundles_to_unpack[line.pk], processed_lines
            )
        line.quantity -= bundles_to_unpack[line.pk]
        if line.quantity:
            line.save(update_fields=["quantity"])

    line_ids_to_delete = [
        line.pk for line in lines_to_unpack.values() if not line.quantity
    ]
    FulfillmentLine.objects.filter(pk__in=line_ids_to_delete).delete()

    return [
        replace(
            line_data,
            line=unpacked_lines[(line_data.line.pk, line_data.bundle_component.pk)],
            bundle_component=None,
        )
        if line_data.bundle_component
        else line_data
        for line_data in fulfillment_lines_data
    ]


def _unpack_component(
    line: FulfillmentLine,
    component: OrderLineBundleComponent,
    bundles_quantity: int,
    processed_lines: dict[int, FulfillmentLine],
) -> FulfillmentLine:
    """Add the component of unpacked bundles to the fulfillment of the given line."""
    stock = None
    if line.stock and component.variant_id:
        stock = Stock.objects.filter(
            warehouse_id=line.stock.warehouse_id,
            product_variant_id=component.variant_id,
        ).first()
    quantity = bundles_quantity * component.quantity
    component_line = FulfillmentLine.objects.filter(
        fulfillment_id=line.fulfillment_id, bundle_component=component, stock=stock
    ).first()
    if component_line:
        component_line = processed_lines.get(component_line.pk, component_line)
        component_line.quantity += quantity
        component_line.save(update_fields=["quantity"])
        return component_line
    return FulfillmentLine.objects.create(
        fulfillment=line.fulfillment,
        order_line=line.order_line,
        bundle_component=component,
        stock=stock,
        quantity=quantity,
        reason=line.reason,
        reason_reference=line.reason_reference,
    )


def get_component_price(
    order_line: OrderLine,
    component: OrderLineBundleComponent,
    order_line_unit_price: Decimal,
    quantity: int = 1,
) -> Decimal:
    """Return the part of the given bundle price that falls to the component.

    The discounts and taxes are split in proportion to the undiscounted prices. The
    price of the bundle itself doesn't belong to any component.
    """
    # the custom price of the line may be lower than the price of the components
    undiscounted_unit_price = max(
        order_line.undiscounted_base_unit_price_amount,
        sum(
            (
                line_component.unit_price_amount * line_component.quantity
                for line_component in order_line.bundle_components.all()
            ),
            Decimal(0),
        ),
    )
    if not undiscounted_unit_price:
        return Decimal(0)
    return quantize_price(
        order_line_unit_price
        * component.unit_price_amount
        * quantity
        / undiscounted_unit_price,
        order_line.currency,
    )
