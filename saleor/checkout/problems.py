import datetime
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass

from ..graphql.core.context import ChannelContext
from ..product.models import ProductChannelListing, ProductVariant
from ..warehouse.models import Stock
from .bundles import get_line_demand
from .fetch import CheckoutInfo, CheckoutLineInfo
from .models import Checkout, CheckoutDelivery, CheckoutLine


@dataclass
class CheckoutLineProblemInsufficientStock:
    available_quantity: int
    line: CheckoutLine
    variant: ChannelContext[ProductVariant] | None = None


@dataclass
class CheckoutLineProblemVariantNotAvailable:
    line: CheckoutLine


@dataclass
class CheckoutProblemDeliveryMethodStale:
    delivery: CheckoutDelivery


@dataclass
class CheckoutProblemDeliveryMethodInvalid:
    delivery: CheckoutDelivery


CHECKOUT_LINE_PROBLEM_TYPE = (
    CheckoutLineProblemInsufficientStock | CheckoutLineProblemVariantNotAvailable
)
CHECKOUT_PROBLEM_TYPE = (
    CheckoutLineProblemInsufficientStock
    | CheckoutLineProblemVariantNotAvailable
    | CheckoutProblemDeliveryMethodStale
    | CheckoutProblemDeliveryMethodInvalid
)

VARIANT_ID = int
PRODUCT_ID = int
CHANNEL_SLUG = str
COUNTRY_CODE = str

CHECKOUT_LINE_PK_TYPE = str


def get_insufficient_stock_lines(
    lines: list["CheckoutLineInfo"],
    variant_stock_map: dict[
        tuple[
            VARIANT_ID,
            CHANNEL_SLUG,
            COUNTRY_CODE,
        ],
        Iterable[Stock],
    ],
    country_code: str,
) -> list[tuple["CheckoutLineInfo", ProductVariant, int]]:
    """Return checkout lines along with their variants with insufficient stock.

    For the bundles, the components with insufficient stock are returned.
    """
    variant_to_quantity_map: dict[int, int] = defaultdict(int)
    variant_to_available_quantity_map: dict[int, int] = {}
    lines_demand = [
        (line_info, variant, quantity)
        for line_info in lines
        for _, variant, quantity in get_line_demand(
            line_info.line, line_info.variant, line_info.bundle
        )
    ]
    for line_info, variant, quantity in lines_demand:
        variant_to_quantity_map[variant.id] += quantity
        variant_stocks = variant_stock_map.get(
            (variant.id, line_info.channel.slug, country_code), []
        )
        variant_to_available_quantity_map[variant.id] = sum(
            [
                stock.available_quantity  # type: ignore[attr-defined]
                for stock in variant_stocks
            ]
        )
    insufficient_stocks = []
    for line_info, variant, _ in lines_demand:
        if not variant.track_inventory:
            continue
        available_quantity = variant_to_available_quantity_map[variant.id]
        if available_quantity < variant_to_quantity_map[variant.id]:
            insufficient_stocks.append((line_info, variant, available_quantity))
    return insufficient_stocks


def line_is_not_available(
    line: "CheckoutLineInfo",
    now: datetime.datetime,
    product_channel_listings_map: dict[
        tuple[
            PRODUCT_ID,
            CHANNEL_SLUG,
        ],
        ProductChannelListing,
    ],
) -> bool:
    product_channel_listing = product_channel_listings_map.get(
        (line.product.id, line.channel.slug), None
    )
    if not product_channel_listing:
        return True

    available_at = product_channel_listing.available_for_purchase_at
    if available_at is not None and available_at > now:
        return True

    if product_channel_listing.is_published is False:
        return True

    if not line.channel_listing:
        return True

    if not line.channel_listing.is_sellable:
        return True

    if line.bundle and not line.bundle.is_available:
        return True

    return False


def get_not_available_lines(
    lines: list["CheckoutLineInfo"],
    product_channel_listings_map: dict[
        tuple[
            PRODUCT_ID,
            CHANNEL_SLUG,
        ],
        ProductChannelListing,
    ],
):
    lines_not_available = []
    now = datetime.datetime.now(tz=datetime.UTC)
    for line in lines:
        if line_is_not_available(line, now, product_channel_listings_map):
            lines_not_available.append(line)

    return lines_not_available


def get_checkout_lines_problems(
    checkout_info: "CheckoutInfo",
    lines: list["CheckoutLineInfo"],
    variant_stock_map: dict[
        tuple[
            VARIANT_ID,
            CHANNEL_SLUG,
            COUNTRY_CODE,
        ],
        Iterable[Stock],
    ],
    product_channel_listings_map: dict[
        tuple[
            PRODUCT_ID,
            CHANNEL_SLUG,
        ],
        ProductChannelListing,
    ],
) -> dict[CHECKOUT_LINE_PK_TYPE, list[CHECKOUT_LINE_PROBLEM_TYPE]]:
    """Return a list of all problems with the checkout lines.

    The stocks need to have annotated available_quantity field.
    """
    problems: dict[CHECKOUT_LINE_PK_TYPE, list[CHECKOUT_LINE_PROBLEM_TYPE]] = (
        defaultdict(list)
    )

    not_available_lines = get_not_available_lines(lines, product_channel_listings_map)
    if not_available_lines:
        for line in not_available_lines:
            problems[str(line.line.pk)].append(
                CheckoutLineProblemVariantNotAvailable(line=line.line)
            )
    not_available_line_pks = {line.line.pk for line in not_available_lines}
    lines = [line for line in lines if line.line.pk not in not_available_line_pks]

    insufficient_stock = get_insufficient_stock_lines(
        lines, variant_stock_map, checkout_info.checkout.country.code
    )
    if insufficient_stock:
        for line_info, variant, available_quantity in insufficient_stock:
            problems[str(line_info.line.pk)].append(
                CheckoutLineProblemInsufficientStock(
                    available_quantity=max(available_quantity, 0),
                    line=line_info.line,
                    variant=ChannelContext(
                        node=variant, channel_slug=line_info.channel.slug
                    ),
                )
            )
    return problems


def get_checkout_problems(
    checkout: Checkout,
    assigned_delivery: CheckoutDelivery | None,
    checkout_lines_problem: dict[
        CHECKOUT_LINE_PK_TYPE, list[CHECKOUT_LINE_PROBLEM_TYPE]
    ],
):
    """Return a list of all problems with the checkout.

    It accepts the list of the checkout line info with the list of the stocks available
    for the given line. It returns a list of the problems with the checkout.

    The stocks need to have annotated available_quantity field.
    """
    problems: list[CHECKOUT_PROBLEM_TYPE] = []
    for line_problems in checkout_lines_problem.values():
        problems.extend(line_problems)

    if assigned_delivery is None:
        return problems

    if (
        checkout.delivery_methods_stale_at
        and checkout.delivery_methods_stale_at < datetime.datetime.now(tz=datetime.UTC)
    ):
        problems.append(CheckoutProblemDeliveryMethodStale(delivery=assigned_delivery))

    if not assigned_delivery:
        return problems

    if not assigned_delivery.is_valid or not assigned_delivery.active:
        problems.append(
            CheckoutProblemDeliveryMethodInvalid(delivery=assigned_delivery)
        )

    return problems
