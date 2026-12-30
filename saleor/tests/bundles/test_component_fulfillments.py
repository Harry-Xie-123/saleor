import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from ...order.models import Order
from ...payment import ChargeStatus, TransactionKind
from ...payment.models import Payment
from ...warehouse.models import Stock
from .utils import (
    DRAFT_ORDER_COMPLETE,
    FULFILL,
    FULFILLMENT_APPROVE,
    FULFILLMENT_CANCEL,
    ORDER_CANCEL,
    RETURN_PRODUCTS,
    get_stock,
    line_input,
    promote,
    warehouse_id,
)


@pytest.fixture
def ship(staff_run, warehouse):
    """Return a function that ships whole bundles or components from the warehouse.

    The keys are the indexes of components, `None` stands for whole bundles.
    """

    def ship(order, quantities, line_index=0, warehouse=warehouse, **kwargs):
        line = order["lines"][line_index]
        lines = []
        for index, quantity in quantities.items():
            line_data = {
                "orderLineId": line["id"],
                "stocks": [
                    {"quantity": quantity, "warehouse": warehouse_id(warehouse)}
                ],
            }
            if index is not None:
                line_data["bundleComponentId"] = line["bundleComponents"][index]["id"]
            lines.append(line_data)
        return staff_run(
            FULFILL,
            order=order["id"],
            input={"notifyCustomer": False, "lines": lines, **kwargs},
        )

    return ship


@pytest.fixture
def give_back(staff_run):
    """Return a function that returns the given fulfillment lines."""

    def give_back(order, lines, **kwargs):
        return staff_run(
            RETURN_PRODUCTS,
            order=order["id"],
            input={"fulfillmentLines": lines, **kwargs},
        )

    return give_back


def create_payment(amount):
    """Create the captured payment for the only order."""
    payment = Payment.objects.create(
        gateway="mirumee.payments.dummy",
        order=Order.objects.get(),
        is_active=True,
        total=amount,
        captured_amount=amount,
        currency="USD",
        charge_status=ChargeStatus.FULLY_CHARGED,
    )
    payment.transactions.create(
        amount=amount,
        currency="USD",
        kind=TransactionKind.CAPTURE,
        gateway_response={},
        is_success=True,
    )


@pytest.fixture
def paid_order(framed_print, create_order, channel_USD, settings):
    """Return the paid order for 2 bundles sold for 140 instead of 150."""
    settings.PLUGINS = ["saleor.plugins.tests.gateways.dummy.DummyGatewayPlugin"]
    bundle = framed_print
    promote(bundle.variant, channel_USD, 10)
    order = create_order(
        [line_input(bundle.variant, [bundle.small, bundle.black], quantity=2)]
    )
    assert order["total"]["gross"]["amount"] == 280
    create_payment(280)
    return order


def return_input(line, quantity, component=None, **kwargs):
    data = {"fulfillmentLineId": line["id"], "quantity": quantity, **kwargs}
    if component:
        data["bundleComponentId"] = component["id"]
    return data


def get_quantities(order_data):
    """Return shipped bundles, along with shipped quantities of their components."""
    (line,) = order_data["lines"]
    return (
        line["quantityFulfilled"],
        [component["quantityFulfilled"] for component in line["bundleComponents"]],
    )


def get_fulfilled_lines(order_data, order, status):
    """Return quantities of the lines, with component indexes, by the status."""
    indexes = {
        component["id"]: index
        for index, component in enumerate(order["lines"][0]["bundleComponents"])
    }
    return sorted(
        (
            indexes[line["bundleComponent"]["id"]] if line["bundleComponent"] else -1,
            line["quantity"],
        )
        for fulfillment in order_data["fulfillments"]
        if fulfillment["status"] == status
        for line in fulfillment["lines"]
    )


def test_ship_single_component(framed_print, bundle_order, ship, query_fulfillments):
    # given
    bundle = framed_print
    small, _ = bundle_order["lines"][0]["bundleComponents"]

    # when
    data = ship(bundle_order, {0: 3})

    # then
    assert not data["errors"]
    (fulfillment,) = data["fulfillments"]
    (line,) = fulfillment["lines"]
    assert line["quantity"] == 3
    assert line["bundleComponent"] == {"id": small["id"]}
    assert get_stock(bundle.small.variant) == (97, 0)
    assert get_stock(bundle.black.variant) == (100, 6)
    order_data = query_fulfillments(bundle_order)
    assert order_data["status"] == "PARTIALLY_FULFILLED"
    assert get_quantities(order_data) == (0, [3, 0])


def test_ship_components_until_bundles_are_complete(
    bundle_order, ship, query_fulfillments
):
    # given
    order = bundle_order

    for quantities, expected_status, expected_quantities in [
        ({0: 2, 1: 1}, "PARTIALLY_FULFILLED", (0, [2, 1])),
        ({1: 2}, "PARTIALLY_FULFILLED", (1, [2, 3])),
        ({1: 3}, "PARTIALLY_FULFILLED", (2, [2, 6])),
        ({0: 1}, "FULFILLED", (3, [3, 6])),
    ]:
        # when
        data = ship(order, quantities)

        # then
        assert not data["errors"]
        order_data = query_fulfillments(order)
        assert order_data["status"] == expected_status
        assert get_quantities(order_data) == expected_quantities


def test_ship_whole_bundles_and_components_together(
    framed_print, bundle_order, ship, query_fulfillments
):
    # given
    bundle = framed_print

    # when
    data = ship(bundle_order, {None: 2, 1: 2})

    # then
    assert not data["errors"]
    lines = data["fulfillments"][0]["lines"]
    assert sorted(
        (line["bundleComponent"] is not None, line["quantity"]) for line in lines
    ) == [(False, 2), (True, 2)]
    assert get_stock(bundle.small.variant) == (98, 1)
    assert get_stock(bundle.black.variant) == (94, 0)
    order_data = query_fulfillments(bundle_order)
    assert order_data["status"] == "PARTIALLY_FULFILLED"
    assert get_quantities(order_data) == (2, [2, 6])


@pytest.mark.parametrize(
    "quantities",
    [
        {1: 7},
        {0: 4},
        {None: 4},
        # a single bundle takes a small paper as well
        {None: 1, 0: 3},
        {None: 2, 1: 3},
    ],
)
def test_ship_more_than_ordered(
    quantities, framed_print, bundle_order, ship, query_fulfillments
):
    # given
    bundle = framed_print

    # when
    data = ship(bundle_order, quantities)

    # then
    (error,) = data["errors"]
    assert error["code"] == "FULFILL_ORDER_LINE"
    assert error["orderLines"] == [bundle_order["lines"][0]["id"]]
    assert get_stock(bundle.small.variant) == (100, 3)
    assert get_stock(bundle.black.variant) == (100, 6)
    assert get_quantities(query_fulfillments(bundle_order)) == (0, [0, 0])


def test_whole_bundles_need_all_components(bundle_order, ship, query_fulfillments):
    # given
    # 3 small papers and 3 black frames are left, enough for a single whole bundle
    assert not ship(bundle_order, {1: 3})["errors"]

    # when
    too_many_data = ship(bundle_order, {None: 2})
    data = ship(bundle_order, {None: 1})

    # then
    assert [error["code"] for error in too_many_data["errors"]] == [
        "FULFILL_ORDER_LINE"
    ]
    assert not data["errors"]
    assert get_quantities(query_fulfillments(bundle_order)) == (1, [1, 5])


def test_ship_component_with_insufficient_stock(
    framed_print, bundle_order, ship, query_fulfillments
):
    # given
    bundle = framed_print
    Stock.objects.filter(product_variant=bundle.black.variant).update(quantity=3)

    # when
    failed_data = ship(bundle_order, {0: 1, 1: 4})
    data = ship(bundle_order, {0: 1})

    # then
    assert [error["code"] for error in failed_data["errors"]] == ["INSUFFICIENT_STOCK"]
    assert not data["errors"]
    assert get_stock(bundle.small.variant) == (99, 2)
    assert get_stock(bundle.black.variant) == (3, 6)
    assert get_quantities(query_fulfillments(bundle_order)) == (0, [1, 0])


def test_ship_components_from_different_warehouses(
    framed_print, second_warehouse, bundle_order, ship, warehouse, query_fulfillments
):
    # given
    bundle = framed_print

    # when
    small_data = ship(bundle_order, {0: 3})
    black_data = ship(bundle_order, {1: 6}, warehouse=second_warehouse)

    # then
    assert not small_data["errors"]
    assert not black_data["errors"]
    assert get_stock(bundle.small.variant, warehouse) == (97, 0)
    assert get_stock(bundle.black.variant, warehouse) == (100, 0)
    assert get_stock(bundle.black.variant, second_warehouse) == (44, 0)
    order_data = query_fulfillments(bundle_order)
    assert order_data["status"] == "FULFILLED"
    assert get_quantities(order_data) == (3, [3, 6])


def test_component_waiting_for_approval(
    framed_print,
    bundle_order,
    ship,
    staff_run,
    query_fulfillments,
    site_settings,
):
    # given
    bundle = framed_print
    site_settings.fulfillment_auto_approve = False
    site_settings.save(update_fields=["fulfillment_auto_approve"])

    # when
    data = ship(bundle_order, {1: 4})

    # then
    assert not data["errors"]
    (fulfillment,) = data["fulfillments"]
    assert fulfillment["status"] == "WAITING_FOR_APPROVAL"
    assert get_stock(bundle.black.variant) == (100, 6)
    assert query_fulfillments(bundle_order)["status"] != "PARTIALLY_FULFILLED"

    # when
    data = staff_run(FULFILLMENT_APPROVE, id=fulfillment["id"])

    # then
    assert not data["errors"]
    assert get_stock(bundle.small.variant) == (100, 3)
    assert get_stock(bundle.black.variant) == (96, 2)
    order_data = query_fulfillments(bundle_order)
    assert order_data["status"] == "PARTIALLY_FULFILLED"
    assert get_quantities(order_data) == (0, [0, 4])


@pytest.mark.parametrize("auto_approve", [True, False])
def test_cancel_fulfillment_of_component(
    auto_approve,
    framed_print,
    bundle_order,
    ship,
    staff_run,
    warehouse,
    query_fulfillments,
    site_settings,
):
    # given
    bundle = framed_print
    site_settings.fulfillment_auto_approve = auto_approve
    site_settings.save(update_fields=["fulfillment_auto_approve"])
    (fulfillment,) = ship(bundle_order, {None: 1, 1: 3})["fulfillments"]

    # when
    data = staff_run(
        FULFILLMENT_CANCEL,
        id=fulfillment["id"],
        input={"warehouseId": warehouse_id(warehouse)} if auto_approve else None,
    )

    # then
    assert not data["errors"]
    assert get_stock(bundle.small.variant) == (100, 3)
    assert get_stock(bundle.black.variant) == (100, 6)
    order_data = query_fulfillments(bundle_order)
    assert order_data["status"] == "UNFULFILLED"
    assert get_quantities(order_data) == (0, [0, 0])

    # when
    data = ship(bundle_order, {None: 3})

    # then
    assert not data["errors"]


def test_return_component_of_whole_bundles(
    framed_print, bundle_order, ship, give_back, query_fulfillments
):
    # given
    bundle = framed_print
    _, black = bundle_order["lines"][0]["bundleComponents"]
    (fulfillment,) = ship(bundle_order, {None: 3})["fulfillments"]
    (line,) = fulfillment["lines"]

    # when
    # 3 frames come from 2 bundles
    data = give_back(bundle_order, [return_input(line, 3, black)])

    # then
    assert not data["errors"]
    assert data["returnFulfillment"]["status"] == "RETURNED"
    order_data = query_fulfillments(bundle_order)
    assert order_data["status"] == "PARTIALLY_RETURNED"
    assert get_fulfilled_lines(order_data, bundle_order, "RETURNED") == [(1, 3)]
    # one bundle is left untouched, and the rest of the unpacked ones is separate
    assert get_fulfilled_lines(order_data, bundle_order, "FULFILLED") == [
        (-1, 1),
        (0, 2),
        (1, 1),
    ]
    assert get_quantities(order_data) == (3, [3, 6])
    assert get_stock(bundle.black.variant) == (94, 0)


def test_return_remaining_components_of_unpacked_bundle(
    bundle_order, ship, give_back, query_fulfillments
):
    # given
    order = bundle_order
    small, black = order["lines"][0]["bundleComponents"]
    (fulfillment,) = ship(order, {None: 3})["fulfillments"]
    (line,) = fulfillment["lines"]
    assert not give_back(order, [return_input(line, 1, small)])["errors"]
    order_data = query_fulfillments(order)
    lines = {
        line["bundleComponent"]["id"] if line["bundleComponent"] else None: line
        for fulfillment in order_data["fulfillments"]
        if fulfillment["status"] == "FULFILLED"
        for line in fulfillment["lines"]
    }

    # when
    data = give_back(
        order, [return_input(lines[None], 2), return_input(lines[black["id"]], 2)]
    )

    # then
    assert not data["errors"]
    order_data = query_fulfillments(order)
    assert order_data["status"] == "RETURNED"
    assert get_fulfilled_lines(order_data, order, "FULFILLED") == []


def test_return_different_components_together(
    bundle_order, ship, give_back, query_fulfillments
):
    # given
    order = bundle_order
    small, black = order["lines"][0]["bundleComponents"]
    (fulfillment,) = ship(order, {None: 3})["fulfillments"]
    (line,) = fulfillment["lines"]

    # when
    data = give_back(
        order,
        [
            return_input(line, 1),
            return_input(line, 1, small),
            return_input(line, 2, black),
        ],
    )

    # then
    assert not data["errors"]
    order_data = query_fulfillments(order)
    assert order_data["status"] == "PARTIALLY_RETURNED"
    assert get_fulfilled_lines(order_data, order, "RETURNED") == [
        (-1, 1),
        (0, 1),
        (1, 2),
    ]
    assert get_fulfilled_lines(order_data, order, "FULFILLED") == [(-1, 1)]


@pytest.mark.parametrize(
    ("bundles_quantity", "small_quantity", "black_quantity"),
    [(0, 4, 0), (0, 0, 7), (1, 0, 5), (3, 1, 0)],
)
def test_return_more_than_shipped(
    bundles_quantity,
    small_quantity,
    black_quantity,
    bundle_order,
    ship,
    give_back,
    query_fulfillments,
):
    # given
    order = bundle_order
    small, black = order["lines"][0]["bundleComponents"]
    (fulfillment,) = ship(order, {None: 3})["fulfillments"]
    (line,) = fulfillment["lines"]

    # when
    data = give_back(
        order,
        [
            return_input(line, quantity, component)
            for quantity, component in [
                (bundles_quantity, None),
                (small_quantity, small),
                (black_quantity, black),
            ]
            if quantity
        ],
    )

    # then
    assert [error["code"] for error in data["errors"]] == ["INVALID_QUANTITY"]
    order_data = query_fulfillments(order)
    assert order_data["status"] == "FULFILLED"
    assert get_fulfilled_lines(order_data, order, "FULFILLED") == [(-1, 3)]


def test_return_separately_shipped_component(
    bundle_order, ship, give_back, query_fulfillments
):
    # given
    order = bundle_order
    (fulfillment,) = ship(order, {1: 5})["fulfillments"]
    (line,) = fulfillment["lines"]

    # when
    data = give_back(order, [return_input(line, 2)])

    # then
    assert not data["errors"]
    order_data = query_fulfillments(order)
    assert order_data["status"] == "PARTIALLY_RETURNED"
    assert get_fulfilled_lines(order_data, order, "RETURNED") == [(1, 2)]
    assert get_fulfilled_lines(order_data, order, "FULFILLED") == [(1, 3)]


def test_return_all_components_separately(
    bundle_order, ship, give_back, query_fulfillments
):
    # given
    order = bundle_order
    (fulfillment,) = ship(order, {0: 3, 1: 6})["fulfillments"]

    # when
    data = give_back(
        order, [return_input(line, line["quantity"]) for line in fulfillment["lines"]]
    )

    # then
    assert not data["errors"]
    assert query_fulfillments(order)["status"] == "RETURNED"


@pytest.mark.parametrize(
    ("returned", "expected_amount"),
    [
        # the bundle was sold for 140 instead of 150
        ({"bundles": 1}, 140),
        # 20 * 140 / 150
        ({"small": 1}, 18.67),
        # 2 * 15 * 140 / 150
        ({"black": 2}, 28),
        # the base price is not refunded, even if no component is left
        ({"small": 1, "black": 2}, 46.67),
        ({"bundles": 1, "black": 1}, 154),
    ],
)
@pytest.mark.parametrize("shipped_separately", [True, False])
def test_refund_returned_components(
    shipped_separately, returned, expected_amount, paid_order, ship, give_back
):
    # given
    order = paid_order
    small, black = order["lines"][0]["bundleComponents"]
    components = {"bundles": None, "small": small, "black": black}
    if shipped_separately:
        (fulfillment,) = ship(order, {None: 1, 0: 1, 1: 2})["fulfillments"]
    else:
        (fulfillment,) = ship(order, {None: 2})["fulfillments"]
    lines = {
        line["bundleComponent"]["id"] if line["bundleComponent"] else None: line
        for line in fulfillment["lines"]
    }

    # when
    lines_input = []
    for name, quantity in returned.items():
        component = components[name]
        if component and shipped_separately:
            lines_input.append(return_input(lines[component["id"]], quantity))
        else:
            lines_input.append(return_input(lines[None], quantity, component))
    data = give_back(order, lines_input, refund=True)

    # then
    assert not data["errors"]
    fulfillment = data["returnFulfillment"]
    assert fulfillment["status"] == "REFUNDED_AND_RETURNED"
    assert fulfillment["totalRefundedAmount"]["amount"] == expected_amount


def test_cancel_fulfillment_after_returning_component(
    framed_print,
    bundle_order,
    ship,
    give_back,
    staff_run,
    warehouse,
    query_fulfillments,
):
    # given
    bundle = framed_print
    order = bundle_order
    _, black = order["lines"][0]["bundleComponents"]
    (fulfillment,) = ship(order, {None: 2})["fulfillments"]
    (line,) = fulfillment["lines"]
    assert not give_back(order, [return_input(line, 1, black)])["errors"]

    # when
    data = staff_run(
        FULFILLMENT_CANCEL,
        id=fulfillment["id"],
        input={"warehouseId": warehouse_id(warehouse)},
    )

    # then
    assert not data["errors"]
    # the returned frame is not restocked
    assert get_stock(bundle.small.variant) == (100, 3)
    assert get_stock(bundle.black.variant) == (99, 5)
    assert get_quantities(query_fulfillments(order)) == (0, [0, 1])


def test_fulfillments_do_not_add_queries_per_line(
    framed_print, create_order, ship, query_fulfillments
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
            query_fulfillments(order)
        return len(context)

    single_line_order = create_order(lines[:1])
    many_lines_order = create_order(lines)
    assert not ship(single_line_order, {0: 1})["errors"]
    for line_index in range(len(lines)):
        assert not ship(many_lines_order, {0: 1}, line_index)["errors"]
    count_queries(single_line_order)

    # when
    single_line_queries = count_queries(single_line_order)
    many_lines_queries = count_queries(many_lines_order)

    # then
    assert many_lines_queries == single_line_queries


@pytest.mark.parametrize("shipped_separately", [True, False])
def test_replace_component(
    shipped_separately, bundle_order, ship, give_back, query_fulfillments
):
    # given
    order = bundle_order
    small, _ = order["lines"][0]["bundleComponents"]
    (fulfillment,) = ship(order, {0: 1} if shipped_separately else {None: 1})[
        "fulfillments"
    ]
    (line,) = fulfillment["lines"]

    # when
    data = give_back(
        order,
        [return_input(line, 1, None if shipped_separately else small, replace=True)],
    )

    # then
    assert [error["code"] for error in data["errors"]] == ["INVALID"]
    assert data["replaceOrder"] is None
    assert len(query_fulfillments(order)["fulfillments"]) == 1


def test_replace_whole_shipped_bundle(
    framed_print, bundle_order, ship, give_back, staff_run
):
    # given
    bundle = framed_print
    order = bundle_order
    (fulfillment,) = ship(order, {None: 2, 0: 1})["fulfillments"]
    line = next(line for line in fulfillment["lines"] if not line["bundleComponent"])

    # when
    data = give_back(order, [return_input(line, 1, replace=True)])

    # then
    assert not data["errors"]
    (replaced_line,) = data["replaceOrder"]["lines"]
    assert replaced_line["quantity"] == 1
    assert len(replaced_line["bundleComponents"]) == 2

    # when
    completed_data = staff_run(DRAFT_ORDER_COMPLETE, id=data["replaceOrder"]["id"])
    shipped_data = ship(data["replaceOrder"], {None: 1})

    # then
    assert not completed_data["errors"]
    assert not shipped_data["errors"]
    assert get_stock(bundle.small.variant) == (96, 0)
    assert get_stock(bundle.black.variant) == (94, 2)


def test_return_unfulfilled_bundles_after_shipping_component(
    framed_print, bundle_order, ship, staff_run, query_fulfillments
):
    # given
    bundle = framed_print
    order = bundle_order
    assert not ship(order, {0: 2})["errors"]
    line_id = order["lines"][0]["id"]

    # when
    # only one small paper is left
    too_many_data = staff_run(
        RETURN_PRODUCTS,
        order=order["id"],
        input={"orderLines": [{"orderLineId": line_id, "quantity": 2}]},
    )
    data = staff_run(
        RETURN_PRODUCTS,
        order=order["id"],
        input={"orderLines": [{"orderLineId": line_id, "quantity": 1}]},
    )

    # then
    assert [error["code"] for error in too_many_data["errors"]] == ["INVALID_QUANTITY"]
    assert not data["errors"]
    assert get_stock(bundle.small.variant) == (98, 0)
    assert get_stock(bundle.black.variant) == (100, 4)
    assert get_quantities(query_fulfillments(order)) == (1, [3, 2])


def test_ordinary_lines_and_bundles_in_order_status(
    framed_print, create_variant, create_order, ship, query_fulfillments
):
    # given
    bundle = framed_print
    poster = create_variant("Poster", 10)
    order = create_order(
        [
            line_input(bundle.variant, [bundle.small, bundle.black], quantity=1),
            line_input(poster, quantity=1),
        ]
    )

    # when
    statuses = []
    for quantities, line_index in [({1: 2}, 0), ({None: 1}, 1), ({0: 1}, 0)]:
        assert not ship(order, quantities, line_index)["errors"]
        statuses.append(query_fulfillments(order)["status"])

    # then
    assert statuses == ["PARTIALLY_FULFILLED", "PARTIALLY_FULFILLED", "FULFILLED"]


@pytest.fixture
def order_with_two_bundles(framed_print, create_order):
    bundle = framed_print
    return create_order(
        [
            line_input(bundle.variant, [bundle.small, bundle.black], quantity=2),
            line_input(bundle.variant, [bundle.small, bundle.oak], quantity=2),
        ]
    )


def test_ship_component_of_another_line(
    framed_print, order_with_two_bundles, staff_run, warehouse
):
    # given
    order = order_with_two_bundles
    first_line, second_line = order["lines"]

    # when
    data = staff_run(
        FULFILL,
        order=order["id"],
        input={
            "notifyCustomer": False,
            "lines": [
                {
                    "orderLineId": first_line["id"],
                    "bundleComponentId": second_line["bundleComponents"][0]["id"],
                    "stocks": [{"quantity": 1, "warehouse": warehouse_id(warehouse)}],
                }
            ],
        },
    )

    # then
    assert [error["code"] for error in data["errors"]] == ["NOT_FOUND"]
    assert get_stock(framed_print.small.variant) == (100, 4)


@pytest.mark.parametrize("shipped", ["bundle", "component"])
def test_return_component_of_another_line(
    shipped, order_with_two_bundles, ship, give_back, query_fulfillments
):
    # given
    order = order_with_two_bundles
    index = None if shipped == "bundle" else 0
    (fulfillment,) = ship(order, {index: 1})["fulfillments"]
    (line,) = fulfillment["lines"]
    component = order["lines"][1]["bundleComponents"][0]

    # when
    data = give_back(order, [return_input(line, 1, component)])

    # then
    assert [error["code"] for error in data["errors"]] == ["NOT_FOUND"]
    (fulfillment,) = query_fulfillments(order)["fulfillments"]
    assert fulfillment["status"] == "FULFILLED"


@pytest.mark.parametrize(
    ("price", "expected_amount"),
    [
        # 20 * 200 / 200
        (200, 20),
        # the components cost 20 + 2 * 15 = 50, which is more than the custom price
        (25, 10),
    ],
)
def test_refund_component_of_bundle_with_custom_price(
    price,
    expected_amount,
    framed_print,
    create_draft,
    staff_run,
    ship,
    give_back,
    settings,
):
    # given
    settings.PLUGINS = ["saleor.plugins.tests.gateways.dummy.DummyGatewayPlugin"]
    bundle = framed_print
    order = create_draft(
        [line_input(bundle.variant, [bundle.small, bundle.black], price=price)]
    )["order"]
    assert not staff_run(DRAFT_ORDER_COMPLETE, id=order["id"])["errors"]
    create_payment(price)
    (fulfillment,) = ship(order, {None: 1})["fulfillments"]
    (line,) = fulfillment["lines"]
    small, _ = order["lines"][0]["bundleComponents"]

    # when
    data = give_back(order, [return_input(line, 1, small)], refund=True)

    # then
    assert not data["errors"]
    fulfillment = data["returnFulfillment"]
    assert fulfillment["totalRefundedAmount"]["amount"] == expected_amount


def test_return_component_in_parts(bundle_order, ship, give_back, query_fulfillments):
    # given
    order = bundle_order
    _, black = order["lines"][0]["bundleComponents"]
    (fulfillment,) = ship(order, {None: 3})["fulfillments"]
    (line,) = fulfillment["lines"]
    # it unpacks a single bundle, one of its frames is left
    assert not give_back(order, [return_input(line, 1, black)])["errors"]
    lines = {
        line["bundleComponent"]["id"] if line["bundleComponent"] else None: line
        for fulfillment in query_fulfillments(order)["fulfillments"]
        if fulfillment["status"] == "FULFILLED"
        for line in fulfillment["lines"]
    }

    # when
    data = give_back(
        order,
        [return_input(lines[black["id"]], 1), return_input(lines[None], 3, black)],
    )

    # then
    assert not data["errors"]
    order_data = query_fulfillments(order)
    assert order_data["status"] == "PARTIALLY_RETURNED"
    assert get_fulfilled_lines(order_data, order, "FULFILLED") == [(0, 3), (1, 1)]
    returned = get_fulfilled_lines(order_data, order, "RETURNED")
    assert sum(quantity for index, quantity in returned if index == 1) == 5
    assert get_quantities(order_data) == (3, [3, 6])


def test_cancel_order_after_shipped_component_came_back(
    framed_print, bundle_order, ship, staff_run, warehouse
):
    # given
    bundle = framed_print
    order = bundle_order
    (fulfillment,) = ship(order, {1: 5})["fulfillments"]
    assert get_stock(bundle.black.variant) == (95, 1)
    data = staff_run(
        FULFILLMENT_CANCEL,
        id=fulfillment["id"],
        input={"warehouseId": warehouse_id(warehouse)},
    )
    assert not data["errors"]
    assert get_stock(bundle.black.variant) == (100, 6)

    # when
    data = staff_run(ORDER_CANCEL, id=order["id"])

    # then
    assert not data["errors"]
    assert get_stock(bundle.small.variant) == (100, 0)
    assert get_stock(bundle.black.variant) == (100, 0)


def test_shipping_component_keeps_allocations_of_other_lines(
    framed_print, order_with_two_bundles, ship
):
    # given
    bundle = framed_print
    order = order_with_two_bundles

    # when
    data = ship(order, {0: 2}, line_index=1)

    # then
    assert not data["errors"]
    assert get_stock(bundle.small.variant) == (98, 2)
    data = ship(order, {None: 2}, line_index=0)
    assert not data["errors"]
    assert get_stock(bundle.small.variant) == (96, 0)
    assert get_stock(bundle.black.variant) == (96, 0)
    assert get_stock(bundle.oak.variant) == (100, 2)


def test_replace_bundle_and_return_component_together(
    bundle_order, ship, give_back, query_fulfillments
):
    # given
    order = bundle_order
    small, _ = order["lines"][0]["bundleComponents"]
    (fulfillment,) = ship(order, {None: 3})["fulfillments"]
    (line,) = fulfillment["lines"]

    # when
    data = give_back(
        order, [return_input(line, 1, replace=True), return_input(line, 1, small)]
    )

    # then
    assert not data["errors"]
    (replaced_line,) = data["replaceOrder"]["lines"]
    assert replaced_line["quantity"] == 1
    assert [
        component["quantity"] for component in replaced_line["bundleComponents"]
    ] == [1, 2]
    order_data = query_fulfillments(order)
    assert get_fulfilled_lines(order_data, order, "REPLACED") == [(-1, 1)]
    assert get_fulfilled_lines(order_data, order, "RETURNED") == [(0, 1)]
    assert get_fulfilled_lines(order_data, order, "FULFILLED") == [(-1, 1), (1, 2)]


def test_refund_component_from_separate_line_and_from_bundle(
    paid_order, ship, give_back, query_fulfillments
):
    # given
    order = paid_order
    small, black = order["lines"][0]["bundleComponents"]
    (fulfillment,) = ship(order, {None: 1, 0: 1, 1: 2})["fulfillments"]
    lines = {
        line["bundleComponent"]["id"] if line["bundleComponent"] else None: line
        for line in fulfillment["lines"]
    }

    # when
    data = give_back(
        order,
        [
            return_input(lines[black["id"]], 2, black),
            return_input(lines[None], 1, black),
        ],
        refund=True,
    )

    # then
    assert not data["errors"]
    fulfillment = data["returnFulfillment"]
    # 3 * 15 * 140 / 150
    assert fulfillment["totalRefundedAmount"]["amount"] == 42
    order_data = query_fulfillments(order)
    assert get_fulfilled_lines(order_data, order, "FULFILLED") == [(0, 2), (1, 1)]
