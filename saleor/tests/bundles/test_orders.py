import graphene
import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from measurement.measures import Weight

from ...checkout.models import Checkout
from ...order.models import Order
from ...product.models import ProductVariantChannelListing
from ...warehouse.models import Stock
from .utils import (
    OPTION_DELETE,
    OPTION_UPDATE,
    ORDER_QUERY,
    get_stock,
    line_input,
    run,
    variant_id,
)

CHECKOUT_COMPLETE = """
mutation CheckoutComplete($id: ID!) {
  checkoutComplete(id: $id) {
    order {
      lines {
        isBundle
        bundleComponents {
          productSku
        }
      }
    }
    errors {
      field
      code
      message
      variants
    }
  }
}
"""


@pytest.fixture
def query_order(staff_api_client, permission_manage_orders, permission_manage_products):
    def query(order):
        return run(
            staff_api_client,
            ORDER_QUERY,
            {"id": order["id"]},
            [permission_manage_orders, permission_manage_products],
        )

    return query


@pytest.fixture
def complete_checkout(api_client, channel_USD):
    channel_USD.allow_unpaid_orders = True
    channel_USD.save(update_fields=["allow_unpaid_orders"])

    def complete(checkout):
        return run(api_client, CHECKOUT_COMPLETE, {"id": checkout["id"]})

    return complete


def test_order_contains_snapshot_of_bundle(framed_print, create_order, query_order):
    # given
    bundle = framed_print

    # when
    order = create_order(
        [
            line_input(bundle.variant, [bundle.small, bundle.black], quantity=2),
            line_input(bundle.small.variant),
        ]
    )

    # then
    bundle_line, ordinary_line = query_order(order)["lines"]
    assert bundle_line["isBundle"] is True
    assert bundle_line["quantity"] == 2
    assert bundle_line["productName"] == "Print"
    assert [
        {key: value for key, value in component.items() if key != "id"}
        for component in bundle_line["bundleComponents"]
    ] == [
        {
            "optionName": "Size",
            "productName": "Small paper",
            "variantName": "Small paper variant",
            "productSku": "small-paper",
            "quantity": 1,
            "variant": {"id": variant_id(bundle.small.variant)},
            "unitPrice": {"amount": 20, "currency": "USD"},
        },
        {
            "optionName": "Frame",
            "productName": "Black frame",
            "variantName": "Black frame variant",
            "productSku": "black-frame",
            "quantity": 2,
            "variant": {"id": variant_id(bundle.black.variant)},
            "unitPrice": {"amount": 15, "currency": "USD"},
        },
    ]
    assert ordinary_line["isBundle"] is False
    assert ordinary_line["bundleComponents"] == []


def test_order_allocates_components(framed_print, create_order):
    # given
    bundle = framed_print

    # when
    create_order(
        [
            line_input(bundle.variant, [bundle.small, bundle.black], quantity=2),
            line_input(bundle.variant, [bundle.small, bundle.oak, bundle.wrap]),
            line_input(bundle.black.variant, quantity=3),
        ]
    )

    # then
    assert get_stock(bundle.small.variant) == (100, 3)
    assert get_stock(bundle.large.variant) == (100, 0)
    assert get_stock(bundle.black.variant) == (100, 7)
    assert get_stock(bundle.oak.variant) == (100, 1)
    assert get_stock(bundle.wrap.variant) == (100, 1)


def test_checkout_complete(framed_print, create_checkout, complete_checkout):
    # given
    bundle = framed_print
    checkout = create_checkout(
        [line_input(bundle.variant, [bundle.small, bundle.black], quantity=2)]
    )["checkout"]

    # when
    data = complete_checkout(checkout)

    # then
    assert not data["errors"]
    (line,) = data["order"]["lines"]
    assert line["isBundle"] is True
    assert [component["productSku"] for component in line["bundleComponents"]] == [
        "small-paper",
        "black-frame",
    ]
    assert get_stock(bundle.black.variant) == (100, 4)


def test_order_is_not_affected_by_later_changes(
    framed_print,
    create_order,
    query_order,
    staff_api_client,
    permission_manage_products,
):
    # given
    bundle = framed_print
    order = create_order([line_input(bundle.variant, [bundle.small, bundle.black])])
    expected_order = query_order(order)

    # when
    data = run(
        staff_api_client,
        OPTION_UPDATE,
        {
            "id": bundle.black.option_id,
            "input": {
                "name": "Another frame",
                "updateItems": [{"id": bundle.black.id, "quantity": 7}],
            },
        },
        [permission_manage_products],
    )
    assert not data["errors"]
    ProductVariantChannelListing.objects.update(
        price_amount=1, discounted_price_amount=1
    )
    product = bundle.black.variant.product
    product.name = "Renamed"
    product.save(update_fields=["name"])
    for item in [bundle.small, bundle.wrap]:
        run(staff_api_client, OPTION_DELETE, {"id": item.option_id})

    # then
    assert query_order(order) == expected_order


def test_deleted_component_is_kept_in_order(framed_print, create_order, query_order):
    # given
    bundle = framed_print
    order = create_order([line_input(bundle.variant, [bundle.small, bundle.black])])

    # when
    bundle.black.variant.delete()

    # then
    (line,) = query_order(order)["lines"]
    small, black = line["bundleComponents"]
    assert small["variant"] == {"id": variant_id(bundle.small.variant)}
    assert black["variant"] is None
    assert black["productSku"] == "black-frame"
    assert black["quantity"] == 2


def test_ordinary_line_stays_ordinary_when_variant_becomes_bundle(
    create_variant, create_option, create_order, query_order
):
    # given
    variant = create_variant("Poster", 10, stock=5)
    order = create_order([line_input(variant, quantity=2)])

    # when
    create_option(variant, "Paper", [(create_variant("Paper", 5), 1)])

    # then
    (line,) = query_order(order)["lines"]
    assert line["isBundle"] is False
    assert line["bundleComponents"] == []
    assert get_stock(variant) == (5, 2)


@pytest.mark.parametrize("mutation", ["checkoutComplete", "orderCreateFromCheckout"])
@pytest.mark.parametrize("problem", ["component removed", "component without price"])
def test_unavailable_bundle_cannot_be_ordered(
    problem,
    mutation,
    framed_print,
    create_checkout,
    complete_checkout,
    create_order_from_checkout,
    staff_api_client,
    permission_manage_products,
    channel_USD,
):
    # given
    bundle = framed_print
    checkout = create_checkout(
        [line_input(bundle.variant, [bundle.small, bundle.black])]
    )["checkout"]
    if problem == "component removed":
        run(
            staff_api_client,
            OPTION_UPDATE,
            {
                "id": bundle.black.option_id,
                "input": {"removeItems": [bundle.black.id]},
            },
            [permission_manage_products],
        )
    else:
        ProductVariantChannelListing.objects.filter(
            variant=bundle.black.variant, channel=channel_USD
        ).delete()

    # when
    if mutation == "checkoutComplete":
        data = complete_checkout(checkout)
    else:
        data = create_order_from_checkout(checkout)

    # then
    (error,) = data["errors"]
    assert error["code"] == "UNAVAILABLE_VARIANT_IN_CHANNEL"
    assert error["variants"] == [variant_id(bundle.variant)]
    assert not Order.objects.exists()


@pytest.mark.parametrize("mutation", ["checkoutComplete", "orderCreateFromCheckout"])
def test_bundle_cannot_be_ordered_when_component_was_sold_out(
    mutation,
    framed_print,
    create_checkout,
    complete_checkout,
    create_order_from_checkout,
):
    # given
    bundle = framed_print
    checkout = create_checkout(
        [
            line_input(bundle.variant, [bundle.small, bundle.black], quantity=2),
            line_input(bundle.variant, [bundle.small, bundle.oak], quantity=2),
        ]
    )["checkout"]
    # enough for each of the lines, but not for both of them
    Stock.objects.filter(product_variant=bundle.small.variant).update(quantity=3)

    # when
    if mutation == "checkoutComplete":
        data = complete_checkout(checkout)
    else:
        data = create_order_from_checkout(checkout)

    # then
    assert data["errors"][0]["code"] == "INSUFFICIENT_STOCK"
    assert not Order.objects.exists()
    assert get_stock(bundle.black.variant) == (100, 0)


@pytest.mark.parametrize(
    ("_case", "bundle_shippable", "component_shippable", "expected"),
    [
        ("bundle", True, False, True),
        ("component", False, True, True),
        ("neither", False, False, False),
    ],
)
def test_order_line_shipping_and_weight(
    _case,
    bundle_shippable,
    component_shippable,
    expected,
    create_variant,
    create_option,
    create_checkout,
    create_order_from_checkout,
    checkout_delivery,
):
    # given
    variant = create_variant(
        "Print", 100, stock=None, shippable=bundle_shippable, weight=Weight(kg=1)
    )
    frame = create_variant(
        "Frame", 15, shippable=component_shippable, weight=Weight(kg=2)
    )
    (frame_item,) = create_option(variant, "Frame", [(frame, 3)])
    checkout = create_checkout([line_input(variant, [frame_item], quantity=2)])[
        "checkout"
    ]
    if expected:
        _, checkout_pk = graphene.Node.from_global_id(checkout["id"])
        instance = Checkout.objects.get(pk=checkout_pk)
        instance.assigned_delivery = checkout_delivery(instance)
        instance.save(update_fields=["assigned_delivery"])

    # when
    data = create_order_from_checkout(checkout)

    # then
    assert not data["errors"]
    assert data["order"]["lines"][0]["isShippingRequired"] is expected
    # (1 kg + 3 * 2 kg) * 2
    assert Order.objects.get().weight.kg == 14


def test_bundle_components_do_not_add_queries_per_line(
    framed_print,
    create_order,
    staff_api_client,
    permission_manage_orders,
):
    # given
    bundle = framed_print
    lines = [
        line_input(bundle.variant, [size, frame])
        for size in (bundle.small, bundle.large)
        for frame in (bundle.black, bundle.oak)
    ]

    def count_queries(order):
        with CaptureQueriesContext(connection) as context:
            run(
                staff_api_client,
                ORDER_QUERY,
                {"id": order["id"]},
                [permission_manage_orders],
            )
        return len(context)

    single_line_order = create_order(lines[:1])
    many_lines_order = create_order(lines)
    count_queries(single_line_order)

    # when
    single_line_queries = count_queries(single_line_order)
    many_lines_queries = count_queries(many_lines_order)

    # then
    assert many_lines_queries == single_line_queries
