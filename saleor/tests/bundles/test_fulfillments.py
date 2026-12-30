import pytest

from ...order import FulfillmentStatus, OrderStatus
from ...order.models import Fulfillment, Order
from ...product.models import ProductVariantChannelListing
from ...warehouse.models import Stock
from .utils import (
    DRAFT_ORDER_COMPLETE,
    FULFILL,
    FULFILLMENT_APPROVE,
    FULFILLMENT_CANCEL,
    LINE_DELETE,
    LINE_UPDATE,
    OPTION_DELETE,
    ORDER_CANCEL,
    RETURN_PRODUCTS,
    get_stock,
    line_input,
    promote,
    run,
    variant_id,
    warehouse_id,
)


def test_fulfill_decreases_stock_of_components(
    framed_print, bundle_order, fulfill, warehouse
):
    # given
    bundle = framed_print
    assert get_stock(bundle.small.variant) == (100, 3)
    assert get_stock(bundle.black.variant) == (100, 6)

    # when
    data = fulfill(bundle_order, [(warehouse, 2)])

    # then
    assert not data["errors"]
    assert get_stock(bundle.small.variant) == (98, 1)
    assert get_stock(bundle.black.variant) == (96, 2)
    assert Order.objects.get().status == OrderStatus.PARTIALLY_FULFILLED

    # when
    data = fulfill(bundle_order, [(warehouse, 1)])

    # then
    assert not data["errors"]
    assert get_stock(bundle.small.variant) == (97, 0)
    assert get_stock(bundle.black.variant) == (94, 0)
    assert Order.objects.get().status == OrderStatus.FULFILLED


def test_fulfill_from_many_warehouses(
    framed_print, second_warehouse, bundle_order, fulfill, warehouse
):
    # given
    bundle = framed_print

    # when
    data = fulfill(bundle_order, [(warehouse, 1), (second_warehouse, 2)])

    # then
    assert not data["errors"]
    assert get_stock(bundle.small.variant, warehouse) == (99, 0)
    assert get_stock(bundle.black.variant, warehouse) == (98, 0)
    assert get_stock(bundle.small.variant, second_warehouse) == (48, 0)
    assert get_stock(bundle.black.variant, second_warehouse) == (46, 0)


def test_fulfill_insufficient_stock_of_one_component(
    framed_print, bundle_order, fulfill, warehouse
):
    # given
    bundle = framed_print
    Stock.objects.filter(product_variant=bundle.black.variant).update(quantity=5)

    # when
    data = fulfill(bundle_order, [(warehouse, 3)])

    # then
    (error,) = data["errors"]
    assert error["code"] == "INSUFFICIENT_STOCK"
    assert error["orderLines"] == [bundle_order["lines"][0]["id"]]
    assert get_stock(bundle.small.variant) == (100, 3)
    assert get_stock(bundle.black.variant) == (5, 6)
    assert not Fulfillment.objects.exists()


def test_fulfill_bundles_sharing_component(
    framed_print, create_order, staff_run, warehouse
):
    # given
    bundle = framed_print
    order = create_order(
        [
            line_input(bundle.variant, [bundle.small, bundle.black], quantity=2),
            line_input(bundle.variant, [bundle.small, bundle.oak], quantity=1),
            line_input(bundle.small.variant, quantity=4),
        ]
    )

    # when
    data = staff_run(
        FULFILL,
        order=order["id"],
        input={
            "notifyCustomer": False,
            "lines": [
                {
                    "orderLineId": line["id"],
                    "stocks": [
                        {
                            "quantity": line["quantity"],
                            "warehouse": warehouse_id(warehouse),
                        }
                    ],
                }
                for line in order["lines"]
            ],
        },
    )

    # then
    assert not data["errors"]
    assert get_stock(bundle.small.variant) == (93, 0)
    assert get_stock(bundle.black.variant) == (96, 0)
    assert get_stock(bundle.oak.variant) == (99, 0)


def test_fulfill_component_without_inventory_tracking(
    create_variant, create_option, create_order, fulfill, staff_run, warehouse
):
    # given
    variant = create_variant("Service", 100, stock=None)
    setup = create_variant("Setup", 10, stock=0, track_inventory=False)
    box = create_variant("Box", 5, stock=4)
    (setup_item,) = create_option(variant, "Setup", [(setup, 1)])
    (box_item,) = create_option(variant, "Box", [(box, 1)])
    order = create_order([line_input(variant, [setup_item, box_item], quantity=3)])

    # when
    data = fulfill(order, [(warehouse, 2)])

    # then
    assert not data["errors"]
    assert get_stock(setup) == (0, 0)
    assert get_stock(box) == (2, 1)

    # when
    (fulfillment,) = data["fulfillments"]
    data = staff_run(
        FULFILLMENT_CANCEL,
        id=fulfillment["id"],
        input={"warehouseId": warehouse_id(warehouse)},
    )

    # then
    assert not data["errors"]
    assert get_stock(box) == (4, 3)


def test_fulfillment_waiting_for_approval(
    framed_print, bundle_order, fulfill, staff_run, warehouse, site_settings
):
    # given
    bundle = framed_print
    site_settings.fulfillment_auto_approve = False
    site_settings.save(update_fields=["fulfillment_auto_approve"])

    # when
    data = fulfill(bundle_order, [(warehouse, 2)])

    # then
    assert not data["errors"]
    (fulfillment,) = data["fulfillments"]
    assert fulfillment["status"] == "WAITING_FOR_APPROVAL"
    assert get_stock(bundle.small.variant) == (100, 3)
    assert get_stock(bundle.black.variant) == (100, 6)

    # when
    data = staff_run(FULFILLMENT_APPROVE, id=fulfillment["id"])

    # then
    assert not data["errors"]
    assert data["fulfillment"]["status"] == "FULFILLED"
    assert get_stock(bundle.small.variant) == (98, 1)
    assert get_stock(bundle.black.variant) == (96, 2)


def test_cancel_fulfillment(
    framed_print, second_warehouse, bundle_order, fulfill, staff_run, warehouse
):
    # given
    bundle = framed_print
    (fulfillment,) = fulfill(bundle_order, [(warehouse, 2)])["fulfillments"]

    # when
    data = staff_run(
        FULFILLMENT_CANCEL,
        id=fulfillment["id"],
        input={"warehouseId": warehouse_id(second_warehouse)},
    )

    # then
    assert not data["errors"]
    assert get_stock(bundle.small.variant, warehouse) == (98, 1)
    assert get_stock(bundle.black.variant, warehouse) == (96, 2)
    assert get_stock(bundle.small.variant, second_warehouse) == (52, 2)
    assert get_stock(bundle.black.variant, second_warehouse) == (54, 4)
    assert not Stock.objects.filter(product_variant=bundle.variant).exists()


def test_cancel_fulfillment_waiting_for_approval(
    framed_print, bundle_order, fulfill, staff_run, warehouse, site_settings
):
    # given
    bundle = framed_print
    site_settings.fulfillment_auto_approve = False
    site_settings.save(update_fields=["fulfillment_auto_approve"])
    (fulfillment,) = fulfill(bundle_order, [(warehouse, 2)])["fulfillments"]

    # when
    data = staff_run(FULFILLMENT_CANCEL, id=fulfillment["id"])

    # then
    assert not data["errors"]
    assert get_stock(bundle.small.variant) == (100, 3)
    assert get_stock(bundle.black.variant) == (100, 6)


def test_fulfillment_uses_snapshot_of_components(
    framed_print,
    bundle_order,
    fulfill,
    warehouse,
    staff_api_client,
    permission_manage_products,
):
    # given
    bundle = framed_print
    for item in [bundle.small, bundle.black, bundle.wrap]:
        data = run(
            staff_api_client,
            OPTION_DELETE,
            {"id": item.option_id},
            [permission_manage_products],
        )
        assert not data["errors"]

    # when
    data = fulfill(bundle_order, [(warehouse, 3)])

    # then
    assert not data["errors"]
    assert get_stock(bundle.small.variant) == (97, 0)
    assert get_stock(bundle.black.variant) == (94, 0)


def test_cancel_order(framed_print, bundle_order, staff_run):
    # given
    bundle = framed_print

    # when
    data = staff_run(ORDER_CANCEL, id=bundle_order["id"])

    # then
    assert not data["errors"]
    assert get_stock(bundle.small.variant) == (100, 0)
    assert get_stock(bundle.black.variant) == (100, 0)


@pytest.fixture
def unconfirmed_order(framed_print, create_order, channel_USD):
    channel_USD.automatically_confirm_all_new_orders = False
    channel_USD.save(update_fields=["automatically_confirm_all_new_orders"])
    bundle = framed_print
    order = create_order(
        [
            line_input(bundle.variant, [bundle.small, bundle.black], quantity=3),
            line_input(bundle.variant, [bundle.small, bundle.oak], quantity=1),
        ]
    )
    assert order["status"] == "UNCONFIRMED"
    return order


@pytest.mark.parametrize(
    ("quantity", "small_allocated", "black_allocated"), [(1, 2, 2), (5, 6, 10)]
)
def test_change_quantity_of_unconfirmed_order(
    quantity,
    small_allocated,
    black_allocated,
    framed_print,
    unconfirmed_order,
    staff_run,
):
    # given
    bundle = framed_print

    # when
    data = staff_run(
        LINE_UPDATE, id=unconfirmed_order["lines"][0]["id"], quantity=quantity
    )

    # then
    assert not data["errors"]
    assert data["orderLine"]["quantity"] == quantity
    assert data["orderLine"]["unitPrice"]["gross"]["amount"] == 150
    assert get_stock(bundle.small.variant) == (100, small_allocated)
    assert get_stock(bundle.black.variant) == (100, black_allocated)
    assert get_stock(bundle.oak.variant) == (100, 1)


def test_increase_quantity_of_unconfirmed_order_insufficient_stock(
    framed_print, unconfirmed_order, staff_run
):
    # given
    bundle = framed_print
    Stock.objects.filter(product_variant=bundle.black.variant).update(quantity=7)

    # when
    data = staff_run(LINE_UPDATE, id=unconfirmed_order["lines"][0]["id"], quantity=4)

    # then
    assert data["errors"][0]["code"] == "INSUFFICIENT_STOCK"
    assert get_stock(bundle.small.variant) == (100, 4)
    assert get_stock(bundle.black.variant) == (7, 6)


def test_delete_line_of_unconfirmed_order(framed_print, unconfirmed_order, staff_run):
    # given
    bundle = framed_print

    # when
    data = staff_run(LINE_DELETE, id=unconfirmed_order["lines"][0]["id"])

    # then
    assert not data["errors"]
    assert get_stock(bundle.small.variant) == (100, 1)
    assert get_stock(bundle.black.variant) == (100, 0)
    assert get_stock(bundle.oak.variant) == (100, 1)


def test_return_unfulfilled_bundles(framed_print, bundle_order, staff_run):
    # given
    bundle = framed_print
    line_id = bundle_order["lines"][0]["id"]

    # when
    data = staff_run(
        RETURN_PRODUCTS,
        order=bundle_order["id"],
        input={"orderLines": [{"orderLineId": line_id, "quantity": 2}]},
    )

    # then
    assert not data["errors"]
    assert get_stock(bundle.small.variant) == (100, 1)
    assert get_stock(bundle.black.variant) == (100, 2)


def test_return_fulfilled_bundles(
    framed_print, bundle_order, fulfill, staff_run, warehouse
):
    # given
    bundle = framed_print
    (fulfillment,) = fulfill(bundle_order, [(warehouse, 2)])["fulfillments"]

    # when
    data = staff_run(
        RETURN_PRODUCTS,
        order=bundle_order["id"],
        input={
            "fulfillmentLines": [
                {"fulfillmentLineId": fulfillment["lines"][0]["id"], "quantity": 1}
            ]
        },
    )

    # then
    assert not data["errors"]
    assert Fulfillment.objects.filter(status=FulfillmentStatus.RETURNED).exists()
    # returned items need to be put back on stock manually, like any other product
    assert get_stock(bundle.small.variant) == (98, 1)
    assert get_stock(bundle.black.variant) == (96, 2)


def test_replace_bundles(framed_print, bundle_order, staff_run):
    # given
    bundle = framed_print
    line_id = bundle_order["lines"][0]["id"]

    # when
    data = staff_run(
        RETURN_PRODUCTS,
        order=bundle_order["id"],
        input={
            "orderLines": [{"orderLineId": line_id, "quantity": 2, "replace": True}]
        },
    )

    # then
    assert not data["errors"]
    replace_order = data["replaceOrder"]
    assert replace_order["status"] == "DRAFT"
    (line,) = replace_order["lines"]
    assert line["isBundle"] is True
    assert line["quantity"] == 2
    assert line["unitPrice"]["gross"]["amount"] == 150
    assert [
        (component["variant"], component["quantity"], component["unitPrice"]["amount"])
        for component in line["bundleComponents"]
    ] == [
        ({"id": variant_id(bundle.small.variant)}, 1, 20),
        ({"id": variant_id(bundle.black.variant)}, 2, 15),
    ]
    assert get_stock(bundle.small.variant) == (100, 1)
    assert get_stock(bundle.black.variant) == (100, 2)

    # when
    data = staff_run(DRAFT_ORDER_COMPLETE, id=replace_order["id"])

    # then
    assert not data["errors"]
    assert data["order"]["total"]["gross"]["amount"] == 300
    assert get_stock(bundle.small.variant) == (100, 3)
    assert get_stock(bundle.black.variant) == (100, 6)


@pytest.mark.parametrize("promotion_ended", [True, False])
def test_replacement_order_keeps_price(
    promotion_ended,
    framed_print,
    create_order,
    staff_run,
    channel_USD,
):
    # given
    bundle = framed_print
    promotion = promote(bundle.variant, channel_USD, 10)
    order = create_order(
        [line_input(bundle.variant, [bundle.small, bundle.black], quantity=2)]
    )
    assert order["lines"][0]["unitPrice"]["gross"]["amount"] == 140
    ProductVariantChannelListing.objects.filter(
        variant__in=[bundle.variant, bundle.small.variant]
    ).update(price_amount=500, discounted_price_amount=500)
    if promotion_ended:
        promotion.delete()

    # when
    data = staff_run(
        RETURN_PRODUCTS,
        order=order["id"],
        input={
            "orderLines": [
                {
                    "orderLineId": order["lines"][0]["id"],
                    "quantity": 1,
                    "replace": True,
                }
            ]
        },
    )
    completed_data = staff_run(DRAFT_ORDER_COMPLETE, id=data["replaceOrder"]["id"])

    # then
    (line,) = data["replaceOrder"]["lines"]
    assert line["unitPrice"]["gross"]["amount"] == 140
    assert not completed_data["errors"]
    assert completed_data["order"]["total"]["gross"]["amount"] == 140


def test_replacement_order_insufficient_stock(framed_print, bundle_order, staff_run):
    # given
    bundle = framed_print
    line_id = bundle_order["lines"][0]["id"]
    data = staff_run(
        RETURN_PRODUCTS,
        order=bundle_order["id"],
        input={
            "orderLines": [{"orderLineId": line_id, "quantity": 3, "replace": True}]
        },
    )
    Stock.objects.filter(product_variant=bundle.black.variant).update(quantity=5)

    # when
    data = staff_run(DRAFT_ORDER_COMPLETE, id=data["replaceOrder"]["id"])

    # then
    assert data["errors"][0]["code"] == "INSUFFICIENT_STOCK"
    assert get_stock(bundle.small.variant) == (100, 0)
    assert get_stock(bundle.black.variant) == (5, 0)


def test_approve_fulfillment_insufficient_stock_of_one_component(
    framed_print, bundle_order, fulfill, staff_run, warehouse, site_settings
):
    # given
    bundle = framed_print
    site_settings.fulfillment_auto_approve = False
    site_settings.save(update_fields=["fulfillment_auto_approve"])
    (fulfillment,) = fulfill(bundle_order, [(warehouse, 2)])["fulfillments"]
    Stock.objects.filter(
        product_variant=bundle.black.variant, warehouse=warehouse
    ).update(quantity=3)

    # when
    data = staff_run(FULFILLMENT_APPROVE, id=fulfillment["id"])

    # then
    assert data["errors"][0]["code"] == "INSUFFICIENT_STOCK"
    assert get_stock(bundle.small.variant, warehouse) == (100, 3)
    assert get_stock(bundle.black.variant, warehouse) == (3, 6)
    assert Fulfillment.objects.get().status == FulfillmentStatus.WAITING_FOR_APPROVAL


def test_cancel_fulfillment_of_component_shared_by_options_and_lines(
    create_variant, create_option, create_order, fulfill, staff_run, warehouse
):
    # given
    variant = create_variant("Pair of prints", 100, stock=None)
    paper = create_variant("Paper", 10, stock=20)
    (left,) = create_option(variant, "Left", [(paper, 1)])
    (right,) = create_option(variant, "Right", [(paper, 2)])
    order = create_order(
        [line_input(variant, [left, right], quantity=3), line_input(paper, quantity=2)]
    )
    assert get_stock(paper) == (20, 11)
    (fulfillment,) = fulfill(order, [(warehouse, 2)])["fulfillments"]
    assert get_stock(paper) == (14, 5)

    # when
    data = staff_run(
        FULFILLMENT_CANCEL,
        id=fulfillment["id"],
        input={"warehouseId": warehouse_id(warehouse)},
    )

    # then
    assert not data["errors"]
    assert get_stock(paper) == (20, 11)

    # when
    data = staff_run(ORDER_CANCEL, id=order["id"])

    # then
    assert not data["errors"]
    assert get_stock(paper) == (20, 0)


def test_cancel_order_after_component_was_deleted(
    framed_print, bundle_order, staff_run
):
    # given
    bundle = framed_print
    bundle.black.variant.delete()

    # when
    data = staff_run(ORDER_CANCEL, id=bundle_order["id"])

    # then
    assert not data["errors"]
    assert get_stock(bundle.small.variant) == (100, 0)
