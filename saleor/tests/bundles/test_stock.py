import pytest

from ...checkout.models import Checkout
from ...product.models import ProductVariantChannelListing
from ...warehouse import WarehouseClickAndCollectOption
from ...warehouse.models import Stock, Warehouse
from .utils import (
    CHECKOUT_LINES_DELETE,
    assert_error,
    get_stock,
    line_input,
    run,
    variant_id,
)

COLLECTION_POINTS_QUERY = """
query Checkout($id: ID!) {
  checkout(id: $id) {
    availableCollectionPoints {
      name
    }
  }
}
"""


CHECKOUT_SHIPPING_ADDRESS_UPDATE = """
mutation AddressUpdate($id: ID!, $address: AddressInput!) {
  checkoutShippingAddressUpdate(id: $id, shippingAddress: $address) {
    checkout {
      id
    }
    errors {
      field
      code
      message
    }
  }
}
"""


def set_stock(variant, quantity):
    Stock.objects.filter(product_variant=variant).update(quantity=quantity)


def test_component_stock_limits_bundles(framed_print, create_checkout):
    # given
    bundle = framed_print
    set_stock(bundle.black.variant, 5)

    # when
    data = create_checkout(
        [line_input(bundle.variant, [bundle.small, bundle.black], quantity=2)]
    )
    failed_data = create_checkout(
        [line_input(bundle.variant, [bundle.small, bundle.black], quantity=3)]
    )

    # then
    assert not data["errors"]
    (error,) = failed_data["errors"]
    assert error["code"] == "INSUFFICIENT_STOCK"
    assert error["variants"] == [variant_id(bundle.black.variant)]
    assert failed_data["checkout"] is None


def test_stock_of_bundle_is_ignored(
    framed_print, create_checkout, create_order_from_checkout, warehouse
):
    # given
    bundle = framed_print
    Stock.objects.create(
        product_variant=bundle.variant, warehouse=warehouse, quantity=1
    )

    # when
    data = create_checkout(
        [line_input(bundle.variant, [bundle.small, bundle.black], quantity=3)]
    )

    # then
    assert not data["errors"]
    order_data = create_order_from_checkout(data["checkout"])
    assert not order_data["errors"]
    assert get_stock(bundle.variant) == (1, 0)


def test_demand_is_summed_from_all_bundles(framed_print, create_checkout, add_lines):
    # given
    bundle = framed_print
    set_stock(bundle.small.variant, 5)
    data = create_checkout(
        [
            line_input(bundle.variant, [bundle.small, bundle.black], quantity=2),
            line_input(bundle.variant, [bundle.small, bundle.oak], quantity=2),
        ]
    )
    assert not data["errors"]
    checkout = data["checkout"]

    # when
    failed_data = add_lines(
        checkout, [line_input(bundle.variant, [bundle.small, bundle.oak], quantity=2)]
    )
    data = add_lines(checkout, [line_input(bundle.variant, [bundle.small, bundle.oak])])

    # then
    assert failed_data["errors"][0]["code"] == "INSUFFICIENT_STOCK"
    assert not data["errors"]


@pytest.mark.parametrize("bundle_first", [True, False])
def test_demand_is_summed_with_component_sold_on_its_own(
    bundle_first, framed_print, create_checkout, add_lines
):
    # given
    bundle = framed_print
    set_stock(bundle.black.variant, 7)
    bundle_line = line_input(bundle.variant, [bundle.small, bundle.black], quantity=3)
    component_line = line_input(bundle.black.variant, quantity=2)
    first_line, second_line = (
        (bundle_line, component_line) if bundle_first else (component_line, bundle_line)
    )

    # when
    checkout_data = create_checkout([first_line])
    add_data = add_lines(checkout_data["checkout"], [second_line])
    create_data = create_checkout([first_line, second_line])

    # then
    assert not checkout_data["errors"]
    assert add_data["errors"][0]["code"] == "INSUFFICIENT_STOCK"
    assert create_data["errors"][0]["code"] == "INSUFFICIENT_STOCK"


def test_demand_is_summed_within_a_single_bundle(
    create_variant, create_option, create_checkout, create_order_from_checkout
):
    # given
    variant = create_variant("Pair of prints", 100, stock=None)
    paper = create_variant("Paper", 10, stock=8)
    (left,) = create_option(variant, "Left", [(paper, 1)])
    (right,) = create_option(variant, "Right", [(paper, 2)])

    # when
    failed_data = create_checkout([line_input(variant, [left, right], quantity=3)])
    data = create_checkout([line_input(variant, [left, right], quantity=2)])

    # then
    assert failed_data["errors"][0]["code"] == "INSUFFICIENT_STOCK"
    assert not data["errors"]
    order_data = create_order_from_checkout(data["checkout"])
    assert not order_data["errors"]
    assert get_stock(paper) == (8, 6)


def test_lines_update_checks_stock_of_components(
    framed_print, create_checkout, update_lines
):
    # given
    bundle = framed_print
    set_stock(bundle.small.variant, 5)
    checkout = create_checkout(
        [
            line_input(bundle.variant, [bundle.small, bundle.black], quantity=2),
            line_input(bundle.variant, [bundle.small, bundle.oak], quantity=2),
        ]
    )["checkout"]
    first_line, second_line = checkout["lines"]

    # when
    failed_data = update_lines(checkout, [{"lineId": first_line["id"], "quantity": 4}])
    data = update_lines(
        checkout,
        [
            {"lineId": first_line["id"], "quantity": 4},
            {"lineId": second_line["id"], "quantity": 1},
        ],
    )

    # then
    assert failed_data["errors"][0]["code"] == "INSUFFICIENT_STOCK"
    assert not data["errors"]
    assert [line["quantity"] for line in data["checkout"]["lines"]] == [4, 1]


def test_components_without_inventory_tracking(
    create_variant, create_option, create_checkout, create_order_from_checkout
):
    # given
    variant = create_variant("Service", 100, stock=None)
    setup = create_variant("Setup", 10, stock=0, track_inventory=False)
    box = create_variant("Box", 5, stock=4)
    (setup_item,) = create_option(variant, "Setup", [(setup, 1)])
    (box_item,) = create_option(variant, "Box", [(box, 1)])
    items = [setup_item, box_item]

    # when
    failed_data = create_checkout([line_input(variant, items, quantity=5)])
    data = create_checkout([line_input(variant, items, quantity=4)])

    # then
    assert failed_data["errors"][0]["code"] == "INSUFFICIENT_STOCK"
    assert not data["errors"]
    order_data = create_order_from_checkout(data["checkout"])
    assert not order_data["errors"]
    assert get_stock(setup) == (0, 0)
    assert get_stock(box) == (4, 4)


def test_problem_reports_missing_component(
    framed_print, create_checkout, query_checkout
):
    # given
    bundle = framed_print
    checkout = create_checkout(
        [
            line_input(bundle.variant, [bundle.small, bundle.black], quantity=2),
            line_input(bundle.variant, [bundle.large, bundle.oak]),
        ]
    )["checkout"]

    # when
    set_stock(bundle.black.variant, 3)

    # then
    first_line, second_line = query_checkout(checkout)["lines"]
    assert first_line["problems"] == [
        {
            "__typename": "CheckoutLineProblemInsufficientStock",
            "availableQuantity": 3,
            "variant": {"id": variant_id(bundle.black.variant)},
        }
    ]
    assert second_line["problems"] == []


def test_problem_reports_component_without_price(
    framed_print, create_checkout, query_checkout, channel_USD
):
    # given
    bundle = framed_print
    checkout = create_checkout(
        [line_input(bundle.variant, [bundle.small, bundle.black])]
    )["checkout"]

    # when
    ProductVariantChannelListing.objects.filter(
        variant=bundle.black.variant, channel=channel_USD
    ).update(price_amount=None)

    # then
    (line,) = query_checkout(checkout)["lines"]
    assert [problem["__typename"] for problem in line["problems"]] == [
        "CheckoutLineProblemVariantNotAvailable"
    ]


def test_components_are_reserved(
    framed_print,
    create_checkout,
    update_lines,
    api_client,
    site_settings_with_reservations,
):
    # given
    bundle = framed_print
    set_stock(bundle.black.variant, 10)
    line = line_input(bundle.variant, [bundle.small, bundle.black], quantity=4)
    checkout = create_checkout([line])["checkout"]

    # when
    bundle_data = create_checkout(
        [line_input(bundle.variant, [bundle.large, bundle.black], quantity=2)]
    )
    component_data = create_checkout([line_input(bundle.black.variant, quantity=3)])
    allowed_data = create_checkout([line_input(bundle.black.variant, quantity=2)])

    # then
    assert bundle_data["errors"][0]["code"] == "INSUFFICIENT_STOCK"
    assert component_data["errors"][0]["code"] == "INSUFFICIENT_STOCK"
    assert not allowed_data["errors"]

    # the checkout can use its own reservations and release them
    line_id = checkout["lines"][0]["id"]
    assert not update_lines(checkout, [{"lineId": line_id, "quantity": 3}])["errors"]
    data = create_checkout([line_input(bundle.black.variant, quantity=2)])
    assert not data["errors"]
    run(
        api_client, CHECKOUT_LINES_DELETE, {"id": checkout["id"], "linesIds": [line_id]}
    )
    data = create_checkout([line_input(bundle.black.variant, quantity=6)])
    assert not data["errors"]


def test_reservation_of_component_shared_by_lines(
    framed_print, create_checkout, site_settings_with_reservations
):
    # given
    bundle = framed_print
    set_stock(bundle.small.variant, 10)

    # when
    data = create_checkout(
        [
            line_input(bundle.variant, [bundle.small, bundle.black], quantity=3),
            line_input(bundle.variant, [bundle.small, bundle.oak], quantity=2),
            line_input(bundle.small.variant, quantity=1),
        ]
    )

    # then
    assert not data["errors"]
    failed_data = create_checkout([line_input(bundle.small.variant, quantity=5)])
    assert failed_data["errors"][0]["code"] == "INSUFFICIENT_STOCK"
    data = create_checkout([line_input(bundle.small.variant, quantity=4)])
    assert not data["errors"]


def test_checkout_completion_uses_reserved_components(
    framed_print,
    create_checkout,
    create_order_from_checkout,
    site_settings_with_reservations,
):
    # given
    bundle = framed_print
    set_stock(bundle.black.variant, 4)
    checkout = create_checkout(
        [line_input(bundle.variant, [bundle.small, bundle.black], quantity=2)]
    )["checkout"]

    # when
    data = create_order_from_checkout(checkout)

    # then
    assert not data["errors"]
    assert get_stock(bundle.black.variant) == (4, 4)


def test_collection_points_depend_on_stock_of_components(
    create_variant,
    create_option,
    create_checkout,
    api_client,
    address,
    channel_USD,
    warehouse,
):
    # given
    variant = create_variant("Print", 100, stock=None, shippable=True)
    paper = create_variant("Paper", 20, shippable=True)
    frame = create_variant("Frame", 15, shippable=True)
    (paper_item,) = create_option(variant, "Paper", [(paper, 1)])
    (frame_item,) = create_option(variant, "Frame", [(frame, 2)])
    for name, frame_quantity in [("Enough", 4), ("Not enough", 3)]:
        point = Warehouse.objects.create(
            address=address.get_copy(),
            name=name,
            slug=name.lower().replace(" ", "-"),
            email="point@example.com",
            click_and_collect_option=WarehouseClickAndCollectOption.LOCAL_STOCK,
        )
        point.channels.add(channel_USD)
        Stock.objects.create(warehouse=point, product_variant=paper, quantity=10)
        Stock.objects.create(
            warehouse=point, product_variant=frame, quantity=frame_quantity
        )
    checkout = create_checkout(
        [line_input(variant, [paper_item, frame_item], quantity=2)]
    )["checkout"]

    # when
    data = run(api_client, COLLECTION_POINTS_QUERY, {"id": checkout["id"]})

    # then
    assert [point["name"] for point in data["availableCollectionPoints"]] == ["Enough"]


def test_failed_lines_add_does_not_change_checkout(
    framed_print, create_checkout, add_lines, query_checkout
):
    # given
    bundle = framed_print
    set_stock(bundle.black.variant, 5)
    checkout = create_checkout(
        [line_input(bundle.variant, [bundle.small, bundle.black])]
    )["checkout"]

    # when
    data = add_lines(
        checkout,
        [
            line_input(bundle.variant, [bundle.small, bundle.oak]),
            line_input(bundle.variant, [bundle.small, bundle.black], quantity=2),
        ],
    )

    # then
    assert_error(data, data["errors"][0]["field"], "INSUFFICIENT_STOCK")
    assert [line["quantity"] for line in query_checkout(checkout)["lines"]] == [1]
    assert Checkout.objects.count() == 1


def test_shipping_address_update_checks_only_stock_of_components(
    create_variant,
    create_option,
    create_checkout,
    api_client,
    graphql_address_data,
    warehouse,
):
    # given
    variant = create_variant("Shipped print", 100, stock=None, shippable=True)
    paper = create_variant("Paper", 10, stock=6)
    Stock.objects.create(product_variant=variant, warehouse=warehouse, quantity=1)
    (item,) = create_option(variant, "Paper", [(paper, 2)])
    data = create_checkout([line_input(variant, [item], quantity=3)])
    assert not data["errors"]
    variables = {"id": data["checkout"]["id"], "address": graphql_address_data}

    # when
    data = run(api_client, CHECKOUT_SHIPPING_ADDRESS_UPDATE, variables)
    set_stock(paper, 5)
    failed_data = run(api_client, CHECKOUT_SHIPPING_ADDRESS_UPDATE, variables)

    # then
    assert not data["errors"]
    assert failed_data["errors"][0]["code"] == "INSUFFICIENT_STOCK"


def test_lines_share_component_stock_from_many_warehouses(
    framed_print,
    create_checkout,
    create_order_from_checkout,
    second_warehouse,
    warehouse,
):
    # given
    bundle = framed_print
    black = bundle.black.variant
    Stock.objects.filter(product_variant=black, warehouse=warehouse).update(quantity=4)
    Stock.objects.filter(product_variant=black, warehouse=second_warehouse).update(
        quantity=3
    )

    # when
    data = create_checkout(
        [
            line_input(bundle.variant, [bundle.small, bundle.black], quantity=2),
            line_input(bundle.variant, [bundle.large, bundle.black]),
            line_input(black),
        ]
    )

    # then
    assert not data["errors"]
    data = create_order_from_checkout(data["checkout"])
    assert not data["errors"]
    assert get_stock(black, warehouse) == (4, 4)
    assert get_stock(black, second_warehouse) == (3, 3)
