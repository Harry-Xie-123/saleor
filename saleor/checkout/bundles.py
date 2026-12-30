from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import TYPE_CHECKING, NamedTuple, Protocol

from django.conf import settings
from django.db.models import Exists, OuterRef
from django.utils import timezone
from measurement.measures import Weight

from ..core.weight import zero_weight
from ..product.models import (
    ProductVariant,
    ProductVariantBundleItem,
    ProductVariantBundleOption,
    ProductVariantChannelListing,
)
from .models import Checkout, CheckoutLine, CheckoutLineBundleSelection

if TYPE_CHECKING:
    from uuid import UUID

    from ..graphql.checkout.mutations.utils import CheckoutLineData
    from .fetch import CheckoutLineInfo


class BundleLine(Protocol):
    """Data of the line that is required to resolve its bundle."""

    @property
    def pk(self) -> "UUID": ...

    @property
    def variant_id(self) -> int: ...


class LineDemand(NamedTuple):
    """Quantity of a stock-managed variant needed by a single checkout line."""

    line: CheckoutLine
    variant: ProductVariant
    quantity: int


@dataclass
class BundleComponentInfo:
    option: ProductVariantBundleOption
    item: ProductVariantBundleItem
    channel_listing: ProductVariantChannelListing | None = None

    @property
    def variant(self) -> ProductVariant:
        return self.item.variant

    @property
    def quantity(self) -> int:
        """Quantity of the component in a single bundle."""
        return self.item.quantity

    @property
    def is_sellable(self) -> bool:
        return bool(self.channel_listing and self.channel_listing.is_sellable)


@dataclass
class BundleInfo:
    """Components chosen for a bundle, resolved with the current bundle settings."""

    components: list[BundleComponentInfo] = field(default_factory=list)
    # False when the choices no longer match the options of the bundle
    is_selection_valid: bool = True

    @property
    def is_available(self) -> bool:
        return self.is_selection_valid and all(
            component.is_sellable for component in self.components
        )

    @property
    def item_ids(self) -> frozenset[int] | None:
        """Return the identity of the choices; outdated choices don't have one."""
        if not self.is_selection_valid:
            return None
        return frozenset(component.item.pk for component in self.components)

    @property
    def components_price_amount(self) -> Decimal:
        """Return the price of all components of a single bundle."""
        amount = Decimal(0)
        for component in self.components:
            listing = component.channel_listing
            if listing and listing.price_amount is not None:
                amount += listing.price_amount * component.quantity
        return amount

    @property
    def components_weight(self) -> Weight:
        weight = zero_weight()
        for component in self.components:
            weight += component.variant.get_weight() * component.quantity
        return weight

    @property
    def is_shipping_required(self) -> bool:
        return any(
            component.variant.is_shipping_required() for component in self.components
        )

    def get_component_quantities(self) -> dict[ProductVariant, int]:
        """Return quantities needed for a single bundle, merged by variant."""
        quantities: dict[ProductVariant, int] = defaultdict(int)
        for component in self.components:
            quantities[component.variant] += component.quantity
        return dict(quantities)


BundleOptionsMap = dict[int, list[ProductVariantBundleOption]]


def fetch_bundle_options(
    variant_ids: Iterable[int],
    database_connection_name: str = settings.DATABASE_CONNECTION_DEFAULT_NAME,
) -> BundleOptionsMap:
    """Return options, along with data of the components, for variants being bundles."""
    options = (
        ProductVariantBundleOption.objects.using(database_connection_name)
        .filter(variant_id__in=variant_ids)
        .prefetch_related(
            "items__variant__product__product_type",
            "items__variant__channel_listings",
        )
    )
    options_map: BundleOptionsMap = defaultdict(list)
    for option in options:
        options_map[option.variant_id].append(option)
    return dict(options_map)


def resolve_bundle(
    options: Iterable[ProductVariantBundleOption],
    chosen_items: dict[int, int],
    channel_id: int,
) -> BundleInfo:
    """Match the choices, given as `{option_id: item_id}`, with the bundle options."""
    bundle = BundleInfo()
    matched_options = 0
    for option in options:
        if option.pk not in chosen_items:
            if option.is_required:
                bundle.is_selection_valid = False
            continue
        item_id = chosen_items[option.pk]
        item = next((item for item in option.items.all() if item.pk == item_id), None)
        if item is None:
            continue
        matched_options += 1
        listing = next(
            (
                listing
                for listing in item.variant.channel_listings.all()
                if listing.channel_id == channel_id
            ),
            None,
        )
        bundle.components.append(BundleComponentInfo(option, item, listing))
    if matched_options != len(chosen_items):
        bundle.is_selection_valid = False
    return bundle


def fetch_bundles_for_lines(
    lines: Iterable[BundleLine],
    channel_id: int,
    database_connection_name: str = settings.DATABASE_CONNECTION_DEFAULT_NAME,
) -> dict["UUID", BundleInfo]:
    """Return the bundle info for each of the given lines that contains a bundle."""
    lines = list(lines)
    if not lines:
        return {}

    selections_map: dict[UUID, list[CheckoutLineBundleSelection]] = defaultdict(list)
    for selection in CheckoutLineBundleSelection.objects.using(
        database_connection_name
    ).filter(line_id__in=[line.pk for line in lines]):
        selections_map[selection.line_id].append(selection)
    options_map = fetch_bundle_options(
        {line.variant_id for line in lines}, database_connection_name
    )

    bundles = {}
    for line in lines:
        selections = selections_map.get(line.pk, [])
        options = options_map.get(line.variant_id, [])
        if not options and not selections:
            continue
        chosen_items = {
            selection.option_id: selection.item_id
            for selection in selections
            if selection.option_id and selection.item_id
        }
        bundle = resolve_bundle(options, chosen_items, channel_id)
        if len(chosen_items) != len(selections):
            # the chosen option or component was removed from the bundle
            bundle.is_selection_valid = False
        bundles[line.pk] = bundle
    return bundles


def get_lines_demand(
    lines: Iterable[CheckoutLine],
    channel_id: int,
    database_connection_name: str = settings.DATABASE_CONNECTION_DEFAULT_NAME,
) -> list[LineDemand]:
    """Return variants, whose stocks are needed by lines, along with quantities.

    A bundle is replaced by its components.
    """
    lines = list(lines)
    bundles = fetch_bundles_for_lines(lines, channel_id, database_connection_name)
    demand = []
    for line in lines:
        demand.extend(get_line_demand(line, line.variant, bundles.get(line.pk)))
    return demand


def get_line_demand(
    line: CheckoutLine, variant: ProductVariant, bundle: BundleInfo | None
) -> list[LineDemand]:
    if bundle is None:
        return [LineDemand(line, variant, line.quantity)]
    return [
        LineDemand(line, component_variant, quantity * line.quantity)
        for component_variant, quantity in bundle.get_component_quantities().items()
    ]


def get_lines_info_demand(
    lines_info: Iterable["CheckoutLineInfo"],
) -> list[LineDemand]:
    demand = []
    for line_info in lines_info:
        demand.extend(
            get_line_demand(line_info.line, line_info.variant, line_info.bundle)
        )
    return demand


class BundlesDemand(NamedTuple):
    """Quantities to check when the checkout contains any bundle."""

    # quantities of the bundles themselves, needed to check the quantity limits
    bundles: dict[ProductVariant, int]
    # quantities of the variants used by the bundles, including the quantities that are
    # sold separately in other lines
    components: dict[ProductVariant, int]


def get_bundles_demand(lines_info: Iterable["CheckoutLineInfo"]) -> BundlesDemand:
    """Return the demand of all bundles in the given lines."""
    return _sum_affected_demand(
        [
            (line_info.variant, line_info.bundle, line_info.line.quantity, True)
            for line_info in lines_info
        ]
    )


def get_bundles_demand_after_change(
    lines_info: Iterable["CheckoutLineInfo"],
    lines_data: Iterable["CheckoutLineData"],
    variants: Iterable[ProductVariant],
    *,
    replace: bool,
) -> BundlesDemand:
    """Return the demand of bundles as it will be when the lines data are applied.

    Only the variants that are affected by the change are returned, so an unrelated
    line that is out of stock doesn't block the change.
    """
    variants_map = {str(variant.pk): variant for variant in variants}
    existing_lines = {str(line_info.line.pk): line_info for line_info in lines_info}
    final_lines: list[tuple[ProductVariant, BundleInfo | None, int, bool]] = []
    changed_lines = set()

    for line_data in lines_data:
        line_info = existing_lines.get(line_data.line_id) if line_data.line_id else None
        if line_info:
            changed_lines.add(line_data.line_id)
            variant, bundle = line_info.variant, line_info.bundle
            quantity = line_info.line.quantity
            if line_data.quantity_to_update:
                quantity = (
                    line_data.quantity if replace else quantity + line_data.quantity
                )
        else:
            variant = variants_map[str(line_data.variant_id)]
            bundle, quantity = line_data.bundle, line_data.quantity
        is_affected = line_data.quantity_to_update and quantity > 0
        final_lines.append((variant, bundle, max(quantity, 0), is_affected))

    for line_id, line_info in existing_lines.items():
        if line_id in changed_lines:
            continue
        final_lines.append(
            (line_info.variant, line_info.bundle, line_info.line.quantity, False)
        )

    return _sum_affected_demand(final_lines)


def _sum_affected_demand(
    lines: list[tuple[ProductVariant, BundleInfo | None, int, bool]],
) -> BundlesDemand:
    bundles: dict[ProductVariant, int] = defaultdict(int)
    quantities: dict[ProductVariant, int] = defaultdict(int)
    component_ids: set[int] = set()
    affected_bundle_ids: set[int] = set()
    affected_ids: set[int] = set()

    for variant, bundle, quantity, is_affected in lines:
        if bundle is None:
            quantities[variant] += quantity
            if is_affected:
                affected_ids.add(variant.pk)
            continue
        bundles[variant] += quantity
        if is_affected:
            affected_bundle_ids.add(variant.pk)
        if not quantity or not bundle.is_selection_valid:
            continue
        for component, component_quantity in bundle.get_component_quantities().items():
            quantities[component] += component_quantity * quantity
            component_ids.add(component.pk)
            if is_affected:
                affected_ids.add(component.pk)

    return BundlesDemand(
        bundles={
            variant: quantity
            for variant, quantity in bundles.items()
            if variant.pk in affected_bundle_ids
        },
        components={
            variant: quantity
            for variant, quantity in quantities.items()
            if variant.pk in component_ids & affected_ids
        },
    )


def expire_prices_of_checkouts_with_bundle_items(item_ids: Iterable[int]):
    """Make checkouts recalculate their prices after the items were changed."""
    selections = CheckoutLineBundleSelection.objects.filter(
        item_id__in=item_ids, line__checkout_id=OuterRef("pk")
    )
    now = timezone.now()
    Checkout.objects.filter(Exists(selections)).update(
        price_expiration=now, discount_expiration=now
    )
