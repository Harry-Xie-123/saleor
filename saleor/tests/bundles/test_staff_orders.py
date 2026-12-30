import datetime

import pytest
from django.utils import timezone
from measurement.measures import Weight

from ...order.models import Order, OrderLine
from ...product.models import ProductVariantChannelListing
from ...warehouse.models import Stock
from .utils import (
    DRAFT_ORDER_COMPLETE,
    LINE_UPDATE,
    OPTION_DELETE,
    OPTION_UPDATE,
    ORDER_LINES_CREATE,
    ORDER_QUERY,
    assert_error,
    get_stock,
    line_input,
    promote,
    run,
    variant_id,
)


def set_price(variant, price):
    ProductVariantChannelListing.objects.filter(variant=variant).update(
        price_amount=price, discounted_price_amount=price
    )


def get_unit_prices(order):
    return [line["unitPrice"]["gross"]["amount"] for line in order["lines"]]


@pytest.fixture
def draft(framed_print, create_draft):
    """Return the draft for 2 bundles, each with a small paper and 2 black frames."""
    bundle = framed_print
    data = create_draft(
        [line_input(bundle.variant, [bundle.small, bundle.black], quantity=2)]
    )
    assert not data["errors"]
    return data["order"]


@pytest.fixture
def add_order_lines(staff_run):
    def add(order, lines):
        return staff_run(ORDER_LINES_CREATE, id=order["id"], input=lines)

    return add


@pytest.fixture(params=["draftOrderCreate", "orderLinesCreate"])
def order_with(request, create_variant, create_draft, add_order_lines):
    """Return a function that puts the lines in a draft with either mutation."""

    def create(lines):
        if request.param == "draftOrderCreate":
            return create_draft(lines)
        poster = create_variant("Poster", 10)
        data = create_draft([line_input(poster)])
        assert not data["errors"]
        data = add_order_lines(data["order"], lines)
        if data["order"]:
            data["order"]["lines"] = data["order"]["lines"][1:]
        return data

    return create


def test_order_bundle(framed_print, order_with):
    # given
    bundle = framed_print

    # when
    data = order_with(
        [line_input(bundle.variant, [bundle.black, bundle.small], quantity=2)]
    )

    # then
    assert not data["errors"]
    (line,) = data["order"]["lines"]
    assert line["isBundle"] is True
    assert line["quantity"] == 2
    assert line["unitPrice"]["gross"]["amount"] == 150
    assert [
        (
            component["optionName"],
            component["variant"]["id"],
            component["quantity"],
            component["unitPrice"]["amount"],
        )
        for component in line["bundleComponents"]
    ] == [
        ("Size", variant_id(bundle.small.variant), 1, 20),
        ("Frame", variant_id(bundle.black.variant), 2, 15),
    ]


def test_missing_required_selection(framed_print, order_with):
    # given
    bundle = framed_print

    # when
    data = order_with([line_input(bundle.variant, [bundle.small])])

    # then
    error = assert_error(data, "bundleSelections", "BUNDLE_SELECTION_REQUIRED")
    assert error["variants"] == [variant_id(bundle.variant)]


@pytest.mark.parametrize("case", ["ordinary variant", "repeated option", "other item"])
def test_invalid_selection(case, framed_print, order_with):
    # given
    bundle = framed_print
    if case == "ordinary variant":
        line = line_input(bundle.oak.variant, [bundle.small])
    elif case == "repeated option":
        line = line_input(bundle.variant, [bundle.small, bundle.large, bundle.black])
    else:
        line = line_input(bundle.variant, [bundle.small])
        line["bundleSelections"].append(
            {"optionId": bundle.black.option_id, "itemId": bundle.large.id}
        )

    # when
    data = order_with([line])

    # then
    assert_error(data, "bundleSelections", "INVALID_BUNDLE_SELECTION")


@pytest.mark.parametrize("reason", ["no price", "not available for purchase"])
def test_unavailable_component(reason, framed_print, order_with):
    # given
    bundle = framed_print
    component = bundle.black.variant
    if reason == "no price":
        set_price(component, None)
    else:
        component.channel_listings.update(is_available_for_purchase=False)

    # when
    data = order_with([line_input(bundle.variant, [bundle.small, bundle.black])])

    # then
    error = assert_error(data, "bundleSelections", "NOT_AVAILABLE_IN_CHANNEL")
    assert error["variants"] == [variant_id(component)]


def test_merge_lines_with_the_same_choices(framed_print, order_with):
    # given
    bundle = framed_print

    # when
    data = order_with(
        [
            line_input(bundle.variant, [bundle.small, bundle.black], quantity=1),
            line_input(bundle.variant, [bundle.small, bundle.oak], quantity=2),
            line_input(bundle.variant, [bundle.black, bundle.small], quantity=3),
            line_input(
                bundle.variant,
                [bundle.small, bundle.oak],
                quantity=5,
                forceNewLine=True,
            ),
        ]
    )

    # then
    assert not data["errors"]
    assert sorted(
        (line["quantity"], line["unitPrice"]["gross"]["amount"])
        for line in data["order"]["lines"]
    ) == [(2, 160), (4, 150), (5, 160)]


@pytest.mark.parametrize(
    ("choices", "force_new_line", "expected_quantities"),
    [
        ("same", False, [5]),
        ("same", True, [2, 3]),
        ("different", False, [2, 3]),
        ("with optional item", False, [2, 3]),
    ],
)
def test_add_bundle_to_existing_line(
    choices, force_new_line, expected_quantities, framed_print, draft, add_order_lines
):
    # given
    bundle = framed_print
    items = {
        "same": [bundle.black, bundle.small],
        "different": [bundle.large, bundle.black],
        "with optional item": [bundle.small, bundle.black, bundle.wrap],
    }[choices]

    # when
    data = add_order_lines(
        draft,
        [line_input(bundle.variant, items, quantity=3, forceNewLine=force_new_line)],
    )

    # then
    assert not data["errors"]
    lines = data["order"]["lines"]
    assert sorted(line["quantity"] for line in lines) == expected_quantities
    assert all(line["isBundle"] for line in lines)


def test_ordinary_line_is_not_merged_with_bundle(
    create_variant, create_option, create_draft, add_order_lines
):
    # given
    variant = create_variant("Print", 100)
    paper = create_variant("Paper", 20)
    data = create_draft([line_input(variant, quantity=1)])
    (paper_item,) = create_option(variant, "Paper", [(paper, 1)])

    # when
    data = add_order_lines(
        data["order"], [line_input(variant, [paper_item], quantity=2)]
    )

    # then
    assert not data["errors"]
    assert [
        (line["isBundle"], line["quantity"], line["unitPrice"]["gross"]["amount"])
        for line in data["order"]["lines"]
    ] == [(False, 1, 100), (True, 2, 120)]


def test_custom_price_replaces_whole_price(framed_print, order_with):
    # given
    bundle = framed_print

    # when
    data = order_with(
        [line_input(bundle.variant, [bundle.small, bundle.black], quantity=2, price=90)]
    )

    # then
    assert not data["errors"]
    assert get_unit_prices(data["order"]) == [90]


def test_catalogue_promotion_discounts_only_base_price(
    framed_print, order_with, channel_USD
):
    # given
    bundle = framed_print
    promote(bundle.variant, channel_USD, 10)
    promote(bundle.small.variant, channel_USD, 50)

    # when
    data = order_with([line_input(bundle.variant, [bundle.small, bundle.black])])

    # then
    assert not data["errors"]
    assert get_unit_prices(data["order"]) == [140]


@pytest.fixture
def refresh(add_order_lines, create_variant):
    """Return a function that changes the draft after its prices expired."""

    def refresh(draft):
        OrderLine.objects.exclude(draft_base_price_expire_at=None).update(
            draft_base_price_expire_at=timezone.now() - datetime.timedelta(hours=1)
        )
        data = add_order_lines(draft, [line_input(create_variant("Poster", 10))])
        assert not data["errors"]
        return data["order"]

    return refresh


def test_draft_uses_latest_prices_after_refresh(
    framed_print, draft, staff_run, refresh
):
    # given
    bundle = framed_print
    set_price(bundle.variant, 110)
    set_price(bundle.black.variant, 25)

    # when
    order_before = staff_run(ORDER_QUERY, id=draft["id"])
    order_after = refresh(draft)

    # then
    assert get_unit_prices(order_before) == [150]
    assert get_unit_prices(order_after) == [180, 10]
    assert order_after["total"]["gross"]["amount"] == 370
    assert [
        component["unitPrice"]["amount"]
        for component in order_after["lines"][0]["bundleComponents"]
    ] == [20, 25]


def test_refreshed_draft_keeps_catalogue_promotion_on_base_price(
    framed_print, create_draft, refresh, channel_USD
):
    # given
    bundle = framed_print
    promote(bundle.variant, channel_USD, 10)
    data = create_draft([line_input(bundle.variant, [bundle.small, bundle.black])])
    set_price(bundle.small.variant, 40)

    # when
    order = refresh(data["order"])

    # then
    assert get_unit_prices(order) == [160, 10]


def test_custom_price_is_kept_after_refresh(framed_print, create_draft, refresh):
    # given
    bundle = framed_print
    data = create_draft(
        [line_input(bundle.variant, [bundle.small, bundle.black], price=90)]
    )
    set_price(bundle.small.variant, 40)

    # when
    order = refresh(data["order"])

    # then
    assert get_unit_prices(order) == [90, 10]


def test_complete_draft_allocates_components(framed_print, draft, staff_run):
    # given
    bundle = framed_print
    assert get_stock(bundle.small.variant) == (100, 0)
    assert get_stock(bundle.black.variant) == (100, 0)

    # when
    data = staff_run(DRAFT_ORDER_COMPLETE, id=draft["id"])

    # then
    assert not data["errors"]
    assert data["order"]["total"]["gross"]["amount"] == 300
    assert get_stock(bundle.small.variant) == (100, 2)
    assert get_stock(bundle.black.variant) == (100, 4)


def test_completed_draft_keeps_components_and_prices(framed_print, draft, staff_run):
    # given
    bundle = framed_print
    data = staff_run(DRAFT_ORDER_COMPLETE, id=draft["id"])
    assert not data["errors"]
    set_price(bundle.small.variant, 40)

    # when
    order = staff_run(ORDER_QUERY, id=draft["id"])

    # then
    assert get_unit_prices(order) == [150]
    components = order["lines"][0]["bundleComponents"]
    assert [component["unitPrice"]["amount"] for component in components] == [20, 15]


def test_complete_draft_with_insufficient_stock_of_component(
    framed_print, draft, staff_run
):
    # given
    bundle = framed_print
    Stock.objects.filter(product_variant=bundle.black.variant).update(quantity=3)

    # when
    data = staff_run(DRAFT_ORDER_COMPLETE, id=draft["id"])

    # then
    assert data["errors"][0]["code"] == "INSUFFICIENT_STOCK"
    assert get_stock(bundle.small.variant) == (100, 0)
    assert get_stock(bundle.black.variant) == (3, 0)
    assert Order.objects.get().status == "draft"


@pytest.mark.parametrize("choices", ["same", "different"])
def test_add_bundle_to_unconfirmed_order_allocates_components(
    choices, framed_print, create_order, add_order_lines, channel_USD
):
    # given
    channel_USD.automatically_confirm_all_new_orders = False
    channel_USD.save(update_fields=["automatically_confirm_all_new_orders"])
    bundle = framed_print
    order = create_order(
        [line_input(bundle.variant, [bundle.small, bundle.black], quantity=1)]
    )
    assert order["status"] == "UNCONFIRMED"
    size = bundle.small if choices == "same" else bundle.large

    # when
    data = add_order_lines(
        order, [line_input(bundle.variant, [size, bundle.black], quantity=2)]
    )

    # then
    assert not data["errors"]
    assert len(data["order"]["lines"]) == (1 if choices == "same" else 2)
    assert get_stock(size.variant) == (100, 3 if choices == "same" else 2)
    assert get_stock(bundle.black.variant) == (100, 6)


@pytest.mark.parametrize("shippable", [True, False])
def test_shipping_is_required_by_component(
    shippable, create_variant, create_option, order_with
):
    # given
    variant = create_variant("Digital print", 100, stock=None)
    frame = create_variant("Frame", 10, shippable=shippable)
    (frame_item,) = create_option(variant, "Frame", [(frame, 1)])

    # when
    data = order_with([line_input(variant, [frame_item])])

    # then
    assert not data["errors"]
    assert data["order"]["lines"][0]["isShippingRequired"] is shippable


@pytest.mark.parametrize("change", ["remove item", "delete option", "new option"])
def test_complete_draft_ignores_changes_of_options(
    change,
    framed_print,
    draft,
    staff_run,
    staff_api_client,
    permission_manage_products,
    create_variant,
    create_option,
):
    # given
    bundle = framed_print
    if change == "new option":
        create_option(bundle.variant, "Glass", [(create_variant("Glass", 5), 1)])
    elif change == "remove item":
        data = run(
            staff_api_client,
            OPTION_UPDATE,
            {"id": bundle.small.option_id, "input": {"removeItems": [bundle.small.id]}},
            [permission_manage_products],
        )
        assert not data["errors"]
    else:
        data = run(
            staff_api_client,
            OPTION_DELETE,
            {"id": bundle.small.option_id},
            [permission_manage_products],
        )
        assert not data["errors"]

    # when
    data = staff_run(DRAFT_ORDER_COMPLETE, id=draft["id"])

    # then
    assert not data["errors"]
    assert data["order"]["total"]["gross"]["amount"] == 300
    assert get_stock(bundle.small.variant) == (100, 2)
    assert get_stock(bundle.black.variant) == (100, 4)


@pytest.mark.parametrize(
    ("reason", "expected_code"),
    [
        ("no price", "NOT_AVAILABLE_IN_CHANNEL"),
        ("not available for purchase", "NOT_AVAILABLE_IN_CHANNEL"),
        ("deleted", "NOT_FOUND"),
    ],
)
def test_complete_draft_with_unavailable_component(
    reason, expected_code, framed_print, draft, staff_run
):
    # given
    bundle = framed_print
    component = bundle.black.variant
    if reason == "no price":
        set_price(component, None)
    elif reason == "deleted":
        component.product.delete()
    else:
        component.channel_listings.update(is_available_for_purchase=False)

    # when
    data = staff_run(DRAFT_ORDER_COMPLETE, id=draft["id"])

    # then
    assert expected_code in [error["code"] for error in data["errors"]]
    assert Order.objects.get().status == "draft"
    assert get_stock(bundle.small.variant) == (100, 0)


@pytest.mark.parametrize("second_line", ["bundle", "component"])
def test_new_lines_of_unconfirmed_order_share_stock_of_component(
    second_line,
    framed_print,
    create_variant,
    create_order,
    add_order_lines,
    channel_USD,
):
    # given
    channel_USD.automatically_confirm_all_new_orders = False
    channel_USD.save(update_fields=["automatically_confirm_all_new_orders"])
    bundle = framed_print
    order = create_order([line_input(create_variant("Poster", 10))])
    # enough for each of the lines, but not for both of them
    Stock.objects.filter(product_variant=bundle.small.variant).update(quantity=3)

    # when
    data = add_order_lines(
        order,
        [
            line_input(bundle.variant, [bundle.small, bundle.black], quantity=2),
            line_input(bundle.variant, [bundle.small, bundle.oak], quantity=2)
            if second_line == "bundle"
            else line_input(bundle.small.variant, quantity=2),
        ],
    )

    # then
    assert data["errors"][0]["code"] == "INSUFFICIENT_STOCK"
    assert OrderLine.objects.count() == 1
    assert get_stock(bundle.small.variant) == (3, 0)
    assert get_stock(bundle.black.variant) == (100, 0)


def test_draft_weight_includes_components(create_variant, create_option, order_with):
    # given
    variant = create_variant("Set", 100, stock=None, weight=Weight(kg=1))
    frame = create_variant("Frame", 15, weight=Weight(kg=2))
    (frame_item,) = create_option(variant, "Frame", [(frame, 3)])

    # when
    data = order_with([line_input(variant, [frame_item], quantity=2)])

    # then
    assert not data["errors"]
    # (1 kg + 3 * 2 kg) * 2
    assert Order.objects.get().weight.kg == 14


def test_change_quantity_of_draft_line(framed_print, draft, staff_run):
    # given
    bundle = framed_print

    # when
    data = staff_run(LINE_UPDATE, id=draft["lines"][0]["id"], quantity=5)

    # then
    assert not data["errors"]
    assert data["orderLine"]["unitPrice"]["gross"]["amount"] == 150
    assert get_stock(bundle.small.variant) == (100, 0)
    data = staff_run(DRAFT_ORDER_COMPLETE, id=draft["id"])
    assert not data["errors"]
    assert data["order"]["total"]["gross"]["amount"] == 750
    assert get_stock(bundle.small.variant) == (100, 5)
    assert get_stock(bundle.black.variant) == (100, 10)
