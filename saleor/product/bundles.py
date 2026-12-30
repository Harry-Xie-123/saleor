from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping

from django.conf import settings

from .models import ProductVariantBundleItem, ProductVariantBundleOption


def get_bundle_variant_ids(
    variant_ids: Iterable[int],
    database_connection_name: str = settings.DATABASE_CONNECTION_DEFAULT_NAME,
) -> set[int]:
    """Return ids of the variants that are bundles."""
    return set(
        ProductVariantBundleOption.objects.using(database_connection_name)
        .filter(variant_id__in=variant_ids)
        .order_by()
        .values_list("variant_id", flat=True)
    )


def get_max_bundle_quantity(
    required_options: Iterable[Iterable[ProductVariantBundleItem]],
    available_quantities: Mapping[int, int | None],
) -> int | None:
    """Return how many bundles can be supplied by the best single set of choices.

    `available_quantities` maps the component variant id to the quantity in stock,
    where `None` stands for a component without a stock limit. The returned value is
    `None` when the bundle is not limited by any stock.
    """
    options = [list(items) for items in required_options]
    limits = [
        _get_max_option_quantity(items, available_quantities) for items in options
    ]
    limited = [limit for limit in limits if limit is not None]
    if not limited:
        return None

    # The options may compete for the same component, so the lowest limit is only the
    # upper bound. Each smaller quantity is feasible if the bigger one is.
    low, high = 0, min(limited)
    while low < high:
        middle = (low + high + 1) // 2
        if _is_bundle_quantity_available(options, available_quantities, middle):
            low = middle
        else:
            high = middle - 1
    return low


def _get_max_option_quantity(
    items: list[ProductVariantBundleItem],
    available_quantities: Mapping[int, int | None],
) -> int | None:
    quantities = [0]
    for item in items:
        available_quantity = available_quantities.get(item.variant_id, 0)
        if available_quantity is None:
            return None
        quantities.append(max(available_quantity, 0) // item.quantity)
    return max(quantities)


def _is_bundle_quantity_available(
    options: list[list[ProductVariantBundleItem]],
    available_quantities: Mapping[int, int | None],
    quantity: int,
) -> bool:
    """Check if any set of choices can supply the given quantity of bundles."""
    variant_occurrences = Counter(
        variant_id
        for items in options
        for variant_id in {item.variant_id for item in items}
    )

    def is_available(item: ProductVariantBundleItem, used: Mapping[int, int]) -> bool:
        available_quantity = available_quantities.get(item.variant_id, 0)
        return available_quantity is None or (
            used[item.variant_id] + item.quantity * quantity <= available_quantity
        )

    # Choosing a component that no other option can use never blocks the other options.
    # It leaves only the options that have to share their components to search through.
    nothing_used: Mapping[int, int] = defaultdict(int)
    competing_options = [
        items
        for items in options
        if not any(
            is_available(item, nothing_used)
            and (
                variant_occurrences[item.variant_id] == 1
                or available_quantities.get(item.variant_id, 0) is None
            )
            for item in items
        )
    ]
    competing_options.sort(key=len)

    def can_supply_options(index: int, used: defaultdict[int, int]) -> bool:
        if index == len(competing_options):
            return True
        for item in competing_options[index]:
            if not is_available(item, used):
                continue
            used[item.variant_id] += item.quantity * quantity
            if can_supply_options(index + 1, used):
                return True
            used[item.variant_id] -= item.quantity * quantity
        return False

    return can_supply_options(0, defaultdict(int))
