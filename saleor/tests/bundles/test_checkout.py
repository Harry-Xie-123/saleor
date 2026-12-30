import graphene
import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from measurement.measures import Weight

from ...product.models import ProductVariantChannelListing
from ...shipping import ShippingMethodType
from .utils import (
    CHECKOUT_LINES_DELETE,
    CHECKOUT_QUERY,
    OPTION_DELETE,
    OPTION_UPDATE,
    assert_error,
    line_input,
    run,
    variant_id,
)


def get_choices(line):
    return {
        (selection["option"]["id"], selection["item"]["id"])
        for selection in line["bundleSelections"]
    }


def as_choices(items):
    return {(item.option_id, item.id) for item in items}


def remove_item(item, client, permission):
    data = run(
        client,
        OPTION_UPDATE,
        {"id": item.option_id, "input": {"removeItems": [item.id]}},
        [permission],
    )
    assert not data["errors"]


def test_checkout_create_with_bundle(framed_print, create_checkout, query_checkout):
    # given
    bundle = framed_print
    items = [bundle.small, bundle.black, bundle.wrap]

    # when
    data = create_checkout([line_input(bundle.variant, items, quantity=2)])

    # then
    assert not data["errors"]
    (line,) = data["checkout"]["lines"]
    assert line["quantity"] == 2
    assert line["variant"]["id"] == variant_id(bundle.variant)
    assert get_choices(line) == as_choices(items)
    assert query_checkout(data["checkout"])["lines"][0]["problems"] == []


def test_optional_option_can_be_skipped(framed_print, create_checkout):
    # given
    bundle = framed_print
    items = [bundle.small, bundle.black]

    # when
    data = create_checkout([line_input(bundle.variant, items)])

    # then
    assert not data["errors"]
    (line,) = data["checkout"]["lines"]
    assert get_choices(line) == as_choices(items)


def test_ordinary_line_has_no_selections(create_variant, create_checkout):
    # given
    variant = create_variant("Poster", 10)

    # when
    data = create_checkout([line_input(variant)])

    # then
    assert not data["errors"]
    assert data["checkout"]["lines"][0]["bundleSelections"] == []


def test_same_choices_are_merged(framed_print, create_checkout, add_lines):
    # given
    bundle = framed_print
    data = create_checkout([line_input(bundle.variant, [bundle.small, bundle.black])])

    # when
    data = add_lines(
        data["checkout"],
        [line_input(bundle.variant, [bundle.black, bundle.small], quantity=3)],
    )

    # then
    assert not data["errors"]
    (line,) = data["checkout"]["lines"]
    assert line["quantity"] == 4


def test_different_choices_are_separate_lines(framed_print, create_checkout, add_lines):
    # given
    bundle = framed_print
    data = create_checkout(
        [
            line_input(bundle.variant, [bundle.small, bundle.black], quantity=1),
            line_input(bundle.variant, [bundle.small, bundle.oak], quantity=2),
        ]
    )

    # when
    data = add_lines(
        data["checkout"],
        [
            line_input(
                bundle.variant, [bundle.small, bundle.black, bundle.wrap], quantity=3
            ),
            line_input(bundle.variant, [bundle.small, bundle.oak], quantity=5),
        ],
    )

    # then
    assert not data["errors"]
    quantities = {
        frozenset(get_choices(line)): line["quantity"]
        for line in data["checkout"]["lines"]
    }
    assert quantities == {
        frozenset(as_choices([bundle.small, bundle.black])): 1,
        frozenset(as_choices([bundle.small, bundle.oak])): 7,
        frozenset(as_choices([bundle.small, bundle.black, bundle.wrap])): 3,
    }


def test_force_new_line(framed_print, create_checkout, add_lines):
    # given
    bundle = framed_print
    items = [bundle.small, bundle.black]
    data = create_checkout([line_input(bundle.variant, items)])

    # when
    data = add_lines(
        data["checkout"], [line_input(bundle.variant, items, forceNewLine=True)]
    )

    # then
    assert not data["errors"]
    lines = data["checkout"]["lines"]
    assert [line["quantity"] for line in lines] == [1, 1]
    assert [get_choices(line) for line in lines] == [as_choices(items)] * 2


def test_component_sold_on_its_own_is_a_separate_line(framed_print, create_checkout):
    # given
    bundle = framed_print

    # when
    data = create_checkout(
        [
            line_input(bundle.variant, [bundle.small, bundle.black]),
            line_input(bundle.black.variant, quantity=5),
        ]
    )

    # then
    assert not data["errors"]
    assert [
        (line["variant"]["id"], line["quantity"], len(line["bundleSelections"]))
        for line in data["checkout"]["lines"]
    ] == [
        (variant_id(bundle.variant), 1, 2),
        (variant_id(bundle.black.variant), 5, 0),
    ]


INVALID_SELECTIONS = [
    ("nothing chosen", lambda bundle: [], "BUNDLE_SELECTION_REQUIRED"),
    (
        "only optional item chosen",
        lambda bundle: [bundle.wrap.selection],
        "BUNDLE_SELECTION_REQUIRED",
    ),
    (
        "one required option skipped",
        lambda bundle: [bundle.small.selection, bundle.wrap.selection],
        "BUNDLE_SELECTION_REQUIRED",
    ),
    (
        "two items for one option",
        lambda bundle: [
            bundle.small.selection,
            bundle.large.selection,
            bundle.black.selection,
        ],
        "INVALID_BUNDLE_SELECTION",
    ),
    (
        "item of another option",
        lambda bundle: [
            {"optionId": bundle.small.option_id, "itemId": bundle.oak.id},
            bundle.black.selection,
        ],
        "INVALID_BUNDLE_SELECTION",
    ),
    (
        "item doesn't exist",
        lambda bundle: [
            {
                "optionId": bundle.small.option_id,
                "itemId": graphene.Node.to_global_id("ProductVariantBundleItem", 0),
            },
            bundle.black.selection,
        ],
        "INVALID_BUNDLE_SELECTION",
    ),
]


@pytest.mark.parametrize(("_case", "get_selections", "code"), INVALID_SELECTIONS)
def test_checkout_create_invalid_selections(
    _case, get_selections, code, framed_print, create_checkout
):
    # given
    line = line_input(framed_print.variant)
    line["bundleSelections"] = get_selections(framed_print)

    # when
    data = create_checkout([line])

    # then
    assert_error(data, "bundleSelections", code)
    assert data["checkout"] is None


@pytest.mark.parametrize(("_case", "get_selections", "code"), INVALID_SELECTIONS)
def test_checkout_lines_add_invalid_selections(
    _case,
    get_selections,
    code,
    framed_print,
    create_checkout,
    create_variant,
    add_lines,
    query_checkout,
):
    # given
    poster = create_variant("Poster", 10)
    checkout = create_checkout([line_input(poster)])["checkout"]
    line = line_input(framed_print.variant)
    line["bundleSelections"] = get_selections(framed_print)

    # when
    data = add_lines(checkout, [line_input(poster), line])

    # then
    assert_error(data, "bundleSelections", code)
    (line,) = query_checkout(checkout)["lines"]
    assert line["quantity"] == 1


@pytest.mark.parametrize("selections", [None, "missing"])
def test_bundle_without_selections_field(selections, framed_print, create_checkout):
    # given
    line = line_input(framed_print.variant)
    if selections is None:
        line["bundleSelections"] = None

    # when
    data = create_checkout([line])

    # then
    assert_error(data, "bundleSelections", "BUNDLE_SELECTION_REQUIRED")


def test_selections_of_another_bundle(
    framed_print, create_variant, create_option, create_checkout
):
    # given
    bundle = framed_print
    other_variant = create_variant("Poster", 10, stock=None)
    (other_item,) = create_option(other_variant, "Paper", [(bundle.small.variant, 1)])

    # when
    data = create_checkout([line_input(bundle.variant, [other_item, bundle.black])])

    # then
    assert_error(data, "bundleSelections", "INVALID_BUNDLE_SELECTION")


def test_selections_for_ordinary_variant(framed_print, create_variant, create_checkout):
    # given
    poster = create_variant("Poster", 10)

    # when
    data = create_checkout([line_input(poster, [framed_print.small])])

    # then
    assert_error(data, "bundleSelections", "INVALID_BUNDLE_SELECTION")


@pytest.mark.parametrize("listing", ["missing", "no price", "not for purchase"])
def test_component_not_available_in_channel(
    listing, framed_print, create_checkout, channel_USD
):
    # given
    bundle = framed_print
    listings = ProductVariantChannelListing.objects.filter(
        variant=bundle.oak.variant, channel=channel_USD
    )
    if listing == "missing":
        listings.delete()
    elif listing == "no price":
        listings.update(price_amount=None, discounted_price_amount=None)
    else:
        listings.update(is_available_for_purchase=False)

    # when
    failed_data = create_checkout(
        [line_input(bundle.variant, [bundle.small, bundle.oak])]
    )
    data = create_checkout([line_input(bundle.variant, [bundle.small, bundle.black])])

    # then
    error = assert_error(
        failed_data, "bundleSelections", "UNAVAILABLE_VARIANT_IN_CHANNEL"
    )
    assert error["variants"] == [variant_id(bundle.oak.variant)]
    assert not data["errors"]


def test_component_does_not_need_to_be_published(
    framed_print, create_checkout, query_checkout
):
    # given
    bundle = framed_print
    bundle.oak.variant.product.channel_listings.update(
        is_published=False, available_for_purchase_at=None, visible_in_listings=False
    )

    # when
    data = create_checkout([line_input(bundle.variant, [bundle.small, bundle.oak])])

    # then
    assert not data["errors"]
    assert query_checkout(data["checkout"])["lines"][0]["problems"] == []


def test_quantity_limits(framed_print, create_checkout, add_lines):
    # given
    bundle = framed_print
    bundle.variant.quantity_limit_per_customer = 3
    bundle.variant.save(update_fields=["quantity_limit_per_customer"])
    # limits of the components apply only when they are purchased on their own
    bundle.small.variant.quantity_limit_per_customer = 1
    bundle.small.variant.save(update_fields=["quantity_limit_per_customer"])

    # when
    data = create_checkout(
        [
            line_input(bundle.variant, [bundle.small, bundle.black], quantity=2),
            line_input(bundle.variant, [bundle.small, bundle.oak], quantity=1),
        ]
    )
    failed_data = add_lines(
        data["checkout"], [line_input(bundle.variant, [bundle.small, bundle.oak])]
    )

    # then
    assert not data["errors"]
    assert failed_data["errors"][0]["code"] == "QUANTITY_GREATER_THAN_LIMIT"


def test_lines_update_by_line_id(framed_print, create_checkout, update_lines):
    # given
    bundle = framed_print
    checkout = create_checkout(
        [
            line_input(bundle.variant, [bundle.small, bundle.black], quantity=1),
            line_input(bundle.variant, [bundle.small, bundle.oak], quantity=2),
        ]
    )["checkout"]
    first_line, second_line = checkout["lines"]

    # when
    data = update_lines(checkout, [{"lineId": second_line["id"], "quantity": 5}])

    # then
    assert not data["errors"]
    lines = {line["id"]: line for line in data["checkout"]["lines"]}
    assert lines[first_line["id"]]["quantity"] == 1
    assert lines[second_line["id"]]["quantity"] == 5
    assert get_choices(lines[second_line["id"]]) == get_choices(second_line)


def test_lines_update_by_variant_id(framed_print, create_checkout, update_lines):
    # given
    bundle = framed_print
    checkout = create_checkout(
        [
            line_input(bundle.variant, [bundle.small, bundle.black], quantity=1),
            line_input(bundle.variant, [bundle.small, bundle.oak], quantity=2),
        ]
    )["checkout"]
    first_line, second_line = checkout["lines"]

    # when
    data = update_lines(
        checkout, [line_input(bundle.variant, [bundle.oak, bundle.small], quantity=7)]
    )

    # then
    assert not data["errors"]
    assert {line["id"]: line["quantity"] for line in data["checkout"]["lines"]} == {
        first_line["id"]: 1,
        second_line["id"]: 7,
    }


def test_lines_update_by_variant_id_without_selections(
    framed_print, create_checkout, update_lines
):
    # given
    bundle = framed_print
    checkout = create_checkout(
        [line_input(bundle.variant, [bundle.small, bundle.black])]
    )["checkout"]

    # when
    data = update_lines(checkout, [line_input(bundle.variant, quantity=7)])

    # then
    assert_error(data, "bundleSelections", "BUNDLE_SELECTION_REQUIRED")


def test_lines_update_choices_cannot_be_changed(
    framed_print, create_checkout, update_lines, query_checkout
):
    # given
    bundle = framed_print
    checkout = create_checkout(
        [line_input(bundle.variant, [bundle.small, bundle.black])]
    )["checkout"]
    (line,) = checkout["lines"]

    # when
    data = update_lines(
        checkout,
        [
            {
                "lineId": line["id"],
                "quantity": 1,
                "bundleSelections": [bundle.small.selection, bundle.oak.selection],
            }
        ],
    )

    # then
    assert_error(data, "bundleSelections", "INVALID_BUNDLE_SELECTION")
    (line,) = query_checkout(checkout)["lines"]
    assert get_choices(line) == as_choices([bundle.small, bundle.black])


def test_removed_item_makes_line_unavailable(
    framed_print,
    create_checkout,
    update_lines,
    query_checkout,
    staff_api_client,
    permission_manage_products,
):
    # given
    bundle = framed_print
    checkout = create_checkout(
        [line_input(bundle.variant, [bundle.small, bundle.black])]
    )["checkout"]

    # when
    remove_item(bundle.black, staff_api_client, permission_manage_products)

    # then
    (line,) = query_checkout(checkout)["lines"]
    assert [
        selection["item"] and selection["item"]["id"]
        for selection in line["bundleSelections"]
    ] == [
        bundle.small.id,
        None,
    ]
    assert [problem["__typename"] for problem in line["problems"]] == [
        "CheckoutLineProblemVariantNotAvailable"
    ]
    data = update_lines(checkout, [{"lineId": line["id"], "quantity": 2}])
    assert_error(data, "bundleSelections", "INVALID_BUNDLE_SELECTION")


@pytest.mark.parametrize("change", ["delete option", "add required option"])
def test_changed_options_make_line_unavailable(
    change,
    framed_print,
    create_variant,
    create_option,
    create_checkout,
    query_checkout,
    staff_api_client,
    permission_manage_products,
):
    # given
    bundle = framed_print
    checkout = create_checkout(
        [line_input(bundle.variant, [bundle.small, bundle.black, bundle.wrap])]
    )["checkout"]

    # when
    if change == "delete option":
        run(
            staff_api_client,
            OPTION_DELETE,
            {"id": bundle.wrap.option_id},
            [permission_manage_products],
        )
    else:
        create_option(bundle.variant, "Glass", [(create_variant("Glass", 5), 1)])

    # then
    (line,) = query_checkout(checkout)["lines"]
    assert [problem["__typename"] for problem in line["problems"]] == [
        "CheckoutLineProblemVariantNotAvailable"
    ]
    option_ids = [
        selection["option"] and selection["option"]["id"]
        for selection in line["bundleSelections"]
    ]
    expected_id = None if change == "delete option" else bundle.wrap.option_id
    assert option_ids == [bundle.small.option_id, bundle.black.option_id, expected_id]


def test_line_of_former_ordinary_variant_becomes_unavailable(
    create_variant, create_option, create_checkout, query_checkout
):
    # given
    variant = create_variant("Poster", 10)
    checkout = create_checkout([line_input(variant)])["checkout"]

    # when
    create_option(variant, "Paper", [(create_variant("Paper", 5), 1)])

    # then
    (line,) = query_checkout(checkout)["lines"]
    assert [problem["__typename"] for problem in line["problems"]] == [
        "CheckoutLineProblemVariantNotAvailable"
    ]


def test_optional_option_added_later_keeps_line_available(
    framed_print, create_variant, create_option, create_checkout, query_checkout
):
    # given
    bundle = framed_print
    checkout = create_checkout(
        [line_input(bundle.variant, [bundle.small, bundle.black])]
    )["checkout"]

    # when
    glass = create_variant("Glass", 5)
    create_option(bundle.variant, "Glass", [(glass, 1)], is_required=False)

    # then
    (line,) = query_checkout(checkout)["lines"]
    assert line["problems"] == []


@pytest.mark.parametrize("method", ["delete", "zero quantity"])
def test_stale_line_can_be_removed(
    method,
    framed_print,
    create_checkout,
    update_lines,
    api_client,
    staff_api_client,
    permission_manage_products,
):
    # given
    bundle = framed_print
    checkout = create_checkout(
        [
            line_input(bundle.variant, [bundle.small, bundle.black]),
            line_input(bundle.variant, [bundle.small, bundle.oak]),
        ]
    )["checkout"]
    stale_line, valid_line = checkout["lines"]
    remove_item(bundle.black, staff_api_client, permission_manage_products)

    # when
    if method == "delete":
        data = run(
            api_client,
            CHECKOUT_LINES_DELETE,
            {"id": checkout["id"], "linesIds": [stale_line["id"]]},
        )
    else:
        data = update_lines(checkout, [{"lineId": stale_line["id"], "quantity": 0}])

    # then
    assert not data["errors"]
    assert [line["id"] for line in data["checkout"]["lines"]] == [valid_line["id"]]


@pytest.mark.parametrize(
    ("_case", "bundle_shippable", "component_shippable", "expected"),
    [
        ("bundle", True, False, True),
        ("component", False, True, True),
        ("neither", False, False, False),
    ],
)
def test_shipping_is_required_by_bundle_or_component(
    _case,
    bundle_shippable,
    component_shippable,
    expected,
    create_variant,
    create_option,
    create_checkout,
):
    # given
    variant = create_variant("Course", 100, stock=None, shippable=bundle_shippable)
    book = create_variant("Book", 10, shippable=component_shippable)
    ebook = create_variant("Ebook", 5)
    book_item, ebook_item = create_option(variant, "Book", [(book, 1), (ebook, 1)])

    # when
    book_data = create_checkout([line_input(variant, [book_item])])
    ebook_data = create_checkout([line_input(variant, [ebook_item])])

    # then
    assert book_data["checkout"]["isShippingRequired"] is expected
    assert book_data["checkout"]["lines"][0]["requiresShipping"] is expected
    assert ebook_data["checkout"]["isShippingRequired"] is bundle_shippable


def test_checkout_query_does_not_add_queries_per_line(
    framed_print, create_checkout, api_client
):
    # given
    def count_queries(lines):
        checkout = create_checkout(lines)["checkout"]
        with CaptureQueriesContext(connection) as context:
            run(api_client, CHECKOUT_QUERY, {"id": checkout["id"]})
        return len(context)

    bundle = framed_print
    lines = [
        line_input(bundle.variant, [size, frame, *wrap])
        for size in (bundle.small, bundle.large)
        for frame in (bundle.black, bundle.oak)
        for wrap in ([], [bundle.wrap])
    ]

    # when
    single_line_queries = count_queries(lines[1:2])
    many_lines_queries = count_queries(lines)

    # then
    assert many_lines_queries == single_line_queries


def test_lines_update_by_variant_id_adds_line_for_new_choices(
    framed_print, create_checkout, update_lines
):
    # given
    bundle = framed_print
    checkout = create_checkout(
        [line_input(bundle.variant, [bundle.small, bundle.black], quantity=2)]
    )["checkout"]

    # when
    data = update_lines(
        checkout, [line_input(bundle.variant, [bundle.large, bundle.oak], quantity=3)]
    )

    # then
    assert not data["errors"]
    first_line, second_line = data["checkout"]["lines"]
    assert first_line["quantity"] == 2
    assert second_line["quantity"] == 3
    assert get_choices(second_line) == as_choices([bundle.large, bundle.oak])


SHIPPING_METHODS_QUERY = """
query ShippingMethods($id: ID!) {
  checkout(id: $id) {
    shippingMethods {
      name
    }
  }
}
"""


@pytest.mark.parametrize(
    ("quantity", "expected_methods"), [(1, ["Light"]), (2, ["Heavy"])]
)
def test_weight_of_components_determines_shipping_methods(
    quantity,
    expected_methods,
    create_variant,
    create_option,
    create_checkout,
    api_client,
    shipping_zone,
    channel_USD,
):
    # given
    shipping_zone.shipping_methods.all().delete()
    for name, minimum, maximum in [("Light", 0, 10), ("Heavy", 11, 20)]:
        method = shipping_zone.shipping_methods.create(
            name=name,
            type=ShippingMethodType.WEIGHT_BASED,
            minimum_order_weight=Weight(kg=minimum),
            maximum_order_weight=Weight(kg=maximum),
        )
        method.channel_listings.create(
            channel=channel_USD,
            currency=channel_USD.currency_code,
            minimum_order_price_amount=0,
            price_amount=5,
        )
    variant = create_variant(
        "Print", 100, stock=None, shippable=True, weight=Weight(kg=1)
    )
    frame = create_variant("Frame", 15, weight=Weight(kg=2))
    (frame_item,) = create_option(variant, "Frame", [(frame, 3)])
    # each of the bundles weighs 1 kg + 3 * 2 kg
    data = create_checkout([line_input(variant, [frame_item], quantity=quantity)])

    # when
    checkout = run(api_client, SHIPPING_METHODS_QUERY, {"id": data["checkout"]["id"]})

    # then
    assert [method["name"] for method in checkout["shippingMethods"]] == (
        expected_methods
    )
