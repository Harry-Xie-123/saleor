import datetime
from decimal import Decimal
from types import SimpleNamespace

import graphene
import pytest

from ...product import ProductTypeKind
from ...product.models import (
    Product,
    ProductChannelListing,
    ProductType,
    ProductVariant,
    ProductVariantChannelListing,
)
from ...warehouse.models import Stock, Warehouse
from .utils import (
    CHECKOUT_CREATE,
    CHECKOUT_LINES_ADD,
    CHECKOUT_LINES_UPDATE,
    CHECKOUT_QUERY,
    DRAFT_ORDER_CREATE,
    FULFILL,
    OPTION_CREATE,
    ORDER_CREATE_FROM_CHECKOUT,
    ORDER_FULFILLMENTS,
    BundleItem,
    item_input,
    line_input,
    run,
    variant_id,
    warehouse_id,
)


@pytest.fixture
def create_variant(category, warehouse, channel_USD, default_tax_class):
    """Return a function that creates a product with a single variant."""

    def create(
        name,
        price,
        stock=100,
        *,
        shippable=False,
        track_inventory=True,
        weight=None,
        kind=ProductTypeKind.NORMAL,
    ):
        product_type, _ = ProductType.objects.get_or_create(
            slug=f"bundles-{kind}-{shippable}",
            defaults={
                "name": f"Bundles {kind} {shippable}",
                "has_variants": True,
                "is_shipping_required": shippable,
                "kind": kind,
            },
        )
        product = Product.objects.create(
            name=name,
            slug=name.lower().replace(" ", "-"),
            product_type=product_type,
            category=category,
            tax_class=default_tax_class,
        )
        ProductChannelListing.objects.create(
            product=product,
            channel=channel_USD,
            is_published=True,
            visible_in_listings=True,
            currency=channel_USD.currency_code,
            available_for_purchase_at=datetime.datetime(
                1999, 1, 1, tzinfo=datetime.UTC
            ),
        )
        variant = ProductVariant.objects.create(
            product=product,
            name=f"{name} variant",
            sku=name.lower().replace(" ", "-"),
            track_inventory=track_inventory,
            weight=weight,
        )
        product.default_variant = variant
        product.save(update_fields=["default_variant"])
        ProductVariantChannelListing.objects.create(
            variant=variant,
            channel=channel_USD,
            price_amount=Decimal(price),
            discounted_price_amount=Decimal(price),
            currency=channel_USD.currency_code,
        )
        if stock is not None:
            Stock.objects.create(
                warehouse=warehouse, product_variant=variant, quantity=stock
            )
        return variant

    return create


@pytest.fixture
def create_option(staff_api_client, permission_manage_products):
    """Return a function that adds an option and returns its items."""

    def create(bundle_variant, name, items, *, is_required=True):
        data = run(
            staff_api_client,
            OPTION_CREATE,
            {
                "variantId": variant_id(bundle_variant),
                "input": {
                    "name": name,
                    "isRequired": is_required,
                    "items": [item_input(*item) for item in items],
                },
            },
            [permission_manage_products],
        )
        assert not data["errors"]
        option = data["option"]
        return [
            BundleItem(created["id"], option["id"], variant, quantity)
            for created, (variant, quantity) in zip(option["items"], items, strict=True)
        ]

    return create


@pytest.fixture
def framed_print(create_variant, create_option):
    """Return the bundle: a print with a required size and frame, optionally wrapped.

    The black frame needs two pieces, which gives 100 + 20 + 2 * 15 = 150 together with
    the small size.
    """
    variant = create_variant("Print", 100, stock=None)
    small = create_variant("Small paper", 20)
    large = create_variant("Large paper", 35)
    black = create_variant("Black frame", 15)
    oak = create_variant("Oak frame", 40)
    wrap = create_variant("Gift wrap", 5)
    small_item, large_item = create_option(variant, "Size", [(small, 1), (large, 1)])
    black_item, oak_item = create_option(variant, "Frame", [(black, 2), (oak, 1)])
    (wrap_item,) = create_option(variant, "Wrapping", [(wrap, 1)], is_required=False)
    return SimpleNamespace(
        variant=variant,
        small=small_item,
        large=large_item,
        black=black_item,
        oak=oak_item,
        wrap=wrap_item,
    )


@pytest.fixture
def second_warehouse(address, shipping_zone, channel_USD, framed_print):
    warehouse = Warehouse.objects.create(
        address=address.get_copy(), name="Second", slug="second", email="a@example.com"
    )
    warehouse.shipping_zones.add(shipping_zone)
    warehouse.channels.add(channel_USD)
    Stock.objects.bulk_create(
        Stock(warehouse=warehouse, product_variant=item.variant, quantity=50)
        for item in [framed_print.small, framed_print.black]
    )
    return warehouse


@pytest.fixture
def create_checkout(api_client, channel_USD, graphql_address_data):
    """Return a function that creates a checkout and returns the mutation data."""

    def create(lines, client=api_client, **kwargs):
        return run(
            client,
            CHECKOUT_CREATE,
            {
                "input": {
                    "channel": channel_USD.slug,
                    "email": "customer@example.com",
                    "lines": lines,
                    "billingAddress": graphql_address_data,
                    "shippingAddress": graphql_address_data,
                    **kwargs,
                }
            },
        )

    return create


@pytest.fixture
def add_lines(api_client):
    def add(checkout, lines):
        return run(
            api_client, CHECKOUT_LINES_ADD, {"id": checkout["id"], "lines": lines}
        )

    return add


@pytest.fixture
def update_lines(api_client):
    def update(checkout, lines):
        return run(
            api_client, CHECKOUT_LINES_UPDATE, {"id": checkout["id"], "lines": lines}
        )

    return update


@pytest.fixture
def query_checkout(api_client):
    def query(checkout):
        return run(api_client, CHECKOUT_QUERY, {"id": checkout["id"]})

    return query


@pytest.fixture
def create_order_from_checkout(app_api_client, permission_handle_checkouts):
    """Return a function that turns the checkout into an order."""

    def create(checkout):
        return run(
            app_api_client,
            ORDER_CREATE_FROM_CHECKOUT,
            {"id": checkout["id"]},
            [permission_handle_checkouts],
        )

    return create


@pytest.fixture
def create_order(create_checkout, create_order_from_checkout):
    """Return a function that places an order for the lines."""

    def create(lines):
        data = create_checkout(lines)
        assert not data["errors"]
        data = create_order_from_checkout(data["checkout"])
        assert not data["errors"]
        return data["order"]

    return create


@pytest.fixture
def staff_run(staff_api_client, permission_group_manage_orders):
    permission_group_manage_orders.user_set.add(staff_api_client.user)

    def staff_run(query, **variables):
        return run(staff_api_client, query, variables)

    return staff_run


@pytest.fixture
def fulfill(staff_run):
    """Return a function that fulfills quantities of a single line from warehouses."""

    def fulfill(order, quantities, line_index=0, **kwargs):
        return staff_run(
            FULFILL,
            order=order["id"],
            input={
                "notifyCustomer": False,
                "lines": [
                    {
                        "orderLineId": order["lines"][line_index]["id"],
                        "stocks": [
                            {"quantity": quantity, "warehouse": warehouse_id(warehouse)}
                            for warehouse, quantity in quantities
                        ],
                    }
                ],
                **kwargs,
            },
        )

    return fulfill


@pytest.fixture
def bundle_order(framed_print, create_order):
    """Return the order for 3 bundles, each with a small paper and 2 black frames."""
    bundle = framed_print
    return create_order(
        [line_input(bundle.variant, [bundle.small, bundle.black], quantity=3)]
    )


@pytest.fixture
def query_fulfillments(staff_run):
    """Return a function that returns statuses and fulfillments of the order."""

    def query(order):
        return staff_run(ORDER_FULFILLMENTS, id=order["id"])

    return query


@pytest.fixture
def create_draft(staff_run, channel_USD, graphql_address_data):
    """Return a function that creates a draft order for the lines."""

    def create(lines):
        return staff_run(
            DRAFT_ORDER_CREATE,
            input={
                "channelId": graphene.Node.to_global_id("Channel", channel_USD.pk),
                "userEmail": "customer@example.com",
                "billingAddress": graphql_address_data,
                "shippingAddress": graphql_address_data,
                "lines": lines,
            },
        )

    return create
