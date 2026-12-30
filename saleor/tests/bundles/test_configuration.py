from unittest.mock import patch

import graphene
import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from ...graphql.tests.utils import assert_no_permission, get_graphql_content
from ...product import ProductTypeKind
from ...product.models import ProductVariantChannelListing
from ...warehouse.models import Stock, Warehouse
from .utils import (
    OPTION_CREATE,
    OPTION_DELETE,
    OPTION_UPDATE,
    assert_error,
    item_input,
    line_input,
    run,
    variant_id,
)

VARIANT_QUERY = """
query Variant($id: ID!, $channel: String) {
  productVariant(id: $id, channel: $channel) {
    isBundle
    quantityAvailable
    bundleOptions {
      name
      isRequired
      items {
        quantity
        variant {
          id
        }
      }
    }
    product {
      isAvailable
    }
  }
}
"""


@pytest.fixture
def query_variant(api_client, channel_USD):
    def query(variant):
        return run(
            api_client,
            VARIANT_QUERY,
            {"id": variant_id(variant), "channel": channel_USD.slug},
        )

    return query


@patch("saleor.plugins.manager.PluginsManager.product_variant_updated")
def test_create_option(
    mocked_variant_updated,
    staff_api_client,
    permission_manage_products,
    create_variant,
    query_variant,
):
    # given
    variant = create_variant("Print", 100)
    small = create_variant("Small paper", 20)
    large = create_variant("Large paper", 35)
    assert query_variant(variant)["isBundle"] is False
    assert query_variant(variant)["bundleOptions"] == []

    # when
    data = run(
        staff_api_client,
        OPTION_CREATE,
        {
            "variantId": variant_id(variant),
            "input": {
                "name": "Size",
                "items": [{"variantId": variant_id(small)}, item_input(large, 3)],
            },
        },
        [permission_manage_products],
    )

    # then
    assert not data["errors"]
    assert data["option"]["name"] == "Size"
    assert data["productVariant"]["id"] == variant_id(variant)
    assert data["productVariant"]["isBundle"] is True
    assert query_variant(variant)["isBundle"] is True
    assert query_variant(variant)["bundleOptions"] == [
        {
            "name": "Size",
            "isRequired": True,
            "items": [
                {"quantity": 1, "variant": {"id": variant_id(small)}},
                {"quantity": 3, "variant": {"id": variant_id(large)}},
            ],
        }
    ]
    mocked_variant_updated.assert_called_once()
    (args, kwargs) = mocked_variant_updated.call_args
    assert variant in [*args, *kwargs.values()]


def test_options_are_returned_in_order_of_creation(framed_print, query_variant):
    # given
    bundle = framed_print

    # when
    data = query_variant(bundle.variant)

    # then
    assert [
        (option["name"], option["isRequired"]) for option in data["bundleOptions"]
    ] == [("Size", True), ("Frame", True), ("Wrapping", False)]


@pytest.mark.parametrize(
    ("_case", "query", "variables"),
    [
        ("create", OPTION_CREATE, {"input": {"name": "Size", "items": []}}),
        ("update", OPTION_UPDATE, {"input": {"name": "Paper"}}),
        ("delete", OPTION_DELETE, {}),
    ],
)
def test_configuration_requires_permission(
    _case, query, variables, user_api_client, framed_print
):
    # given
    variables = {
        "id": framed_print.small.option_id,
        "variantId": variant_id(framed_print.variant),
        **variables,
    }

    # when
    response = user_api_client.post_graphql(query, variables)

    # then
    assert_no_permission(response)


@pytest.mark.parametrize(
    ("_case", "name", "quantities", "field", "code"),
    [
        ("blank name", "", [1], "name", "REQUIRED"),
        ("name of spaces", "   ", [1], "name", "REQUIRED"),
        ("no items", "Size", [], "items", "REQUIRED"),
        ("quantity of zero", "Size", [0], "items", "INVALID"),
        ("negative quantity", "Size", [-1], "items", "INVALID"),
        ("the same variant twice", "Size", [1, 2], "items", "DUPLICATED_INPUT_ITEM"),
    ],
)
def test_create_option_invalid_input(
    _case,
    name,
    quantities,
    field,
    code,
    staff_api_client,
    permission_manage_products,
    create_variant,
    query_variant,
):
    # given
    variant = create_variant("Print", 100)
    small = create_variant("Small paper", 20)

    # when
    data = run(
        staff_api_client,
        OPTION_CREATE,
        {
            "variantId": variant_id(variant),
            "input": {
                "name": name,
                "items": [item_input(small, quantity) for quantity in quantities],
            },
        },
        [permission_manage_products],
    )

    # then
    assert_error(data, field, code)
    assert query_variant(variant)["isBundle"] is False


@pytest.mark.parametrize("component", ["itself", "bundle", "gift card"])
def test_create_option_forbidden_component(
    component,
    staff_api_client,
    permission_manage_products,
    create_variant,
    framed_print,
):
    # given
    variant = create_variant("Poster", 100)
    components = {
        "itself": variant,
        "bundle": framed_print.variant,
        "gift card": create_variant("Card", 10, kind=ProductTypeKind.GIFT_CARD),
    }

    # when
    data = run(
        staff_api_client,
        OPTION_CREATE,
        {
            "variantId": variant_id(variant),
            "input": {"name": "Size", "items": [item_input(components[component])]},
        },
        [permission_manage_products],
    )

    # then
    assert_error(data, "items", "INVALID")


@pytest.mark.parametrize("owner", ["gift card", "component"])
def test_create_option_variant_cannot_be_bundle(
    owner,
    staff_api_client,
    permission_manage_products,
    create_variant,
    framed_print,
):
    # given
    variant = {
        "gift card": create_variant("Card", 10, kind=ProductTypeKind.GIFT_CARD),
        "component": framed_print.small.variant,
    }[owner]
    component = create_variant("Pin", 1)

    # when
    data = run(
        staff_api_client,
        OPTION_CREATE,
        {
            "variantId": variant_id(variant),
            "input": {"name": "Size", "items": [item_input(component)]},
        },
        [permission_manage_products],
    )

    # then
    assert_error(data, "variantId", "INVALID")


@patch("saleor.plugins.manager.PluginsManager.product_variant_updated")
def test_update_option(
    mocked_variant_updated,
    staff_api_client,
    permission_manage_products,
    create_variant,
    framed_print,
):
    # given
    bundle = framed_print
    medium = create_variant("Medium paper", 25)

    # when
    data = run(
        staff_api_client,
        OPTION_UPDATE,
        {
            "id": bundle.small.option_id,
            "input": {
                "name": "Paper size",
                "isRequired": False,
                "addItems": [item_input(medium, 4)],
                "updateItems": [{"id": bundle.large.id, "quantity": 2}],
                "removeItems": [bundle.small.id],
            },
        },
        [permission_manage_products],
    )

    # then
    assert not data["errors"]
    option = data["option"]
    assert option["id"] == bundle.small.option_id
    assert option["name"] == "Paper size"
    assert option["isRequired"] is False
    assert [(item["variant"]["id"], item["quantity"]) for item in option["items"]] == [
        (variant_id(bundle.large.variant), 2),
        (variant_id(medium), 4),
    ]
    mocked_variant_updated.assert_called_once()


@pytest.mark.parametrize("name", [None, "Paper"])
def test_update_option_keeps_fields_that_are_not_provided(
    name, staff_api_client, permission_manage_products, framed_print
):
    # given
    option_id = framed_print.wrap.option_id

    # when
    data = run(
        staff_api_client,
        OPTION_UPDATE,
        {"id": option_id, "input": {"name": name, "isRequired": None}},
        [permission_manage_products],
    )

    # then
    assert not data["errors"]
    assert data["option"]["name"] == (name or "Wrapping")
    assert data["option"]["isRequired"] is False
    assert len(data["option"]["items"]) == 1


@pytest.mark.parametrize(
    ("_case", "get_input", "field", "code"),
    [
        ("blank name", lambda bundle: {"name": " "}, "name", "REQUIRED"),
        (
            "no items left",
            lambda bundle: {"removeItems": [bundle.small.id, bundle.large.id]},
            "removeItems",
            "REQUIRED",
        ),
        (
            "variant already in the option",
            lambda bundle: {"addItems": [item_input(bundle.small.variant)]},
            "addItems",
            "DUPLICATED_INPUT_ITEM",
        ),
        (
            "invalid quantity of the added item",
            lambda bundle: {"addItems": [item_input(bundle.wrap.variant, 0)]},
            "addItems",
            "INVALID",
        ),
        (
            "bundle added to itself",
            lambda bundle: {"addItems": [item_input(bundle.variant)]},
            "addItems",
            "INVALID",
        ),
        (
            "invalid quantity of the updated item",
            lambda bundle: {"updateItems": [{"id": bundle.small.id, "quantity": 0}]},
            "updateItems",
            "INVALID",
        ),
        (
            "updated item of another option",
            lambda bundle: {"updateItems": [{"id": bundle.black.id, "quantity": 1}]},
            "updateItems",
            "NOT_FOUND",
        ),
        (
            "removed item of another option",
            lambda bundle: {"removeItems": [bundle.black.id]},
            "removeItems",
            "NOT_FOUND",
        ),
    ],
)
def test_update_option_invalid_input(
    _case,
    get_input,
    field,
    code,
    staff_api_client,
    permission_manage_products,
    framed_print,
    query_variant,
):
    # given
    options = query_variant(framed_print.variant)["bundleOptions"]

    # when
    data = run(
        staff_api_client,
        OPTION_UPDATE,
        {"id": framed_print.small.option_id, "input": get_input(framed_print)},
        [permission_manage_products],
    )

    # then
    assert_error(data, field, code)
    assert query_variant(framed_print.variant)["bundleOptions"] == options


@patch("saleor.plugins.manager.PluginsManager.product_variant_updated")
def test_delete_options(
    mocked_variant_updated,
    staff_api_client,
    permission_manage_products,
    framed_print,
    query_variant,
):
    # given
    bundle = framed_print
    option_ids = [bundle.small.option_id, bundle.black.option_id, bundle.wrap.option_id]

    # when
    results = [
        run(
            staff_api_client,
            OPTION_DELETE,
            {"id": option_id},
            [permission_manage_products],
        )
        for option_id in option_ids
    ]

    # then
    assert not any(data["errors"] for data in results)
    assert [data["option"]["id"] for data in results] == option_ids
    assert [data["productVariant"]["isBundle"] for data in results] == [
        True,
        True,
        False,
    ]
    assert query_variant(bundle.variant)["isBundle"] is False
    assert mocked_variant_updated.call_count == 3


def test_delete_option_not_found(
    staff_api_client, permission_manage_products, framed_print
):
    # given
    option_id = graphene.Node.to_global_id("ProductVariantBundleOption", 0)

    # when
    data = run(
        staff_api_client, OPTION_DELETE, {"id": option_id}, [permission_manage_products]
    )

    # then
    assert_error(data, "id", "NOT_FOUND")


@pytest.mark.parametrize("use_shipping_zones", [True, False])
@pytest.mark.parametrize(
    ("_case", "quantities", "expected_quantity"),
    [
        # one large paper can't be joined with the small ones in a single line
        ("best choice wins", {"small": 5, "large": 1, "black": 100, "oak": 0}, 5),
        ("scarce frame", {"small": 50, "large": 50, "black": 7, "oak": 2}, 3),
        ("option without stock", {"small": 9, "large": 9, "black": 1, "oak": 0}, 0),
        ("optional item is ignored", {"small": 4, "large": 0, "wrap": 0}, 4),
        ("limited per checkout", {"small": 90, "black": 200}, 50),
    ],
)
def test_quantity_available(
    _case,
    quantities,
    expected_quantity,
    use_shipping_zones,
    framed_print,
    query_variant,
    site_settings,
):
    # given
    site_settings.use_legacy_shipping_zone_stock_availability = use_shipping_zones
    site_settings.limit_quantity_per_checkout = 50
    site_settings.save()
    for name, quantity in quantities.items():
        Stock.objects.filter(
            product_variant=getattr(framed_print, name).variant
        ).update(quantity=quantity)

    # when
    data = query_variant(framed_print.variant)

    # then
    assert data["quantityAvailable"] == expected_quantity
    assert data["product"]["isAvailable"] is (expected_quantity > 0)


def test_quantity_available_component_shared_by_options(
    create_variant, create_option, query_variant
):
    # given
    variant = create_variant("Pair of prints", 100, stock=None)
    paper = create_variant("Paper", 10, stock=7)
    canvas = create_variant("Canvas", 10, stock=2)
    create_option(variant, "Left", [(paper, 1)])
    create_option(variant, "Right", [(paper, 1), (canvas, 1)])

    # when
    data = query_variant(variant)

    # then
    # 7 papers make 3 pairs, which is more than 2 pairs with the canvas
    assert data["quantityAvailable"] == 3


def test_quantity_available_components_without_inventory_tracking(
    create_variant, create_option, query_variant, site_settings
):
    # given
    site_settings.limit_quantity_per_checkout = 50
    site_settings.save()
    variant = create_variant("Service", 100, stock=None, track_inventory=False)
    setup = create_variant("Setup", 10, stock=0, track_inventory=False)
    box = create_variant("Box", 10, stock=4)
    create_option(variant, "Setup", [(setup, 1)])

    # when
    unlimited_data = query_variant(variant)
    create_option(variant, "Box", [(box, 1)])
    limited_data = query_variant(variant)

    # then
    assert unlimited_data["quantityAvailable"] == 50
    assert unlimited_data["product"]["isAvailable"] is True
    assert limited_data["quantityAvailable"] == 4


def test_quantity_available_without_any_limit(
    create_variant, create_option, query_variant, site_settings
):
    # given
    site_settings.limit_quantity_per_checkout = None
    site_settings.save()
    variant = create_variant("Service", 100, stock=None)
    setup = create_variant("Setup", 10, stock=0, track_inventory=False)
    create_option(variant, "Setup", [(setup, 1)])

    # when
    data = query_variant(variant)

    # then
    assert data["quantityAvailable"] is None
    assert data["product"]["isAvailable"] is True


def test_quantity_available_ignores_stock_of_bundle(
    create_variant, create_option, query_variant
):
    # given
    variant = create_variant("Print", 100, stock=1)
    paper = create_variant("Paper", 10, stock=6)
    create_option(variant, "Paper", [(paper, 1)])

    # when
    data = query_variant(variant)

    # then
    assert data["quantityAvailable"] == 6


def test_quantity_available_skips_components_without_price(
    framed_print, query_variant, channel_USD
):
    # given
    bundle = framed_print
    Stock.objects.filter(product_variant=bundle.large.variant).update(quantity=3)
    ProductVariantChannelListing.objects.filter(
        variant=bundle.small.variant, channel=channel_USD
    ).update(price_amount=None)

    # when
    data = query_variant(bundle.variant)

    # then
    assert data["quantityAvailable"] == 3


def test_quantity_available_counts_reservations(
    framed_print, query_variant, create_checkout, site_settings_with_reservations
):
    # given
    bundle = framed_print
    Stock.objects.filter(
        product_variant__in=[bundle.small.variant, bundle.large.variant]
    ).update(quantity=5)

    # when
    data = create_checkout(
        [line_input(bundle.variant, [bundle.small, bundle.oak], quantity=2)]
        + [line_input(bundle.variant, [bundle.large, bundle.oak], quantity=1)]
    )

    # then
    assert not data["errors"]
    assert query_variant(bundle.variant)["quantityAvailable"] == 4


def test_quantity_available_uses_stocks_from_many_warehouses(
    framed_print, query_variant, warehouse, address, shipping_zone, channel_USD
):
    # given
    bundle = framed_print
    second_warehouse = Warehouse.objects.create(
        address=address.get_copy(), name="Second", slug="second", email="a@example.com"
    )
    second_warehouse.shipping_zones.add(shipping_zone)
    second_warehouse.channels.add(channel_USD)
    Stock.objects.filter(
        product_variant__in=[bundle.black.variant, bundle.oak.variant]
    ).update(quantity=3)
    Stock.objects.create(
        warehouse=second_warehouse, product_variant=bundle.black.variant, quantity=5
    )

    # when
    data = query_variant(bundle.variant)

    # then
    assert data["quantityAvailable"] == 4


def test_products_with_bundles_do_not_add_queries_per_variant(
    api_client,
    channel_USD,
    create_variant,
    create_option,
):
    # given
    query = """
    query Products($channel: String) {
      products(first: 20, channel: $channel) {
        edges {
          node {
            isAvailable
            variants {
              isBundle
              quantityAvailable
              bundleOptions {
                items {
                  variant {
                    id
                    product {
                      name
                    }
                  }
                }
              }
            }
          }
        }
      }
    }
    """

    def create_bundles(names):
        for name in names:
            variant = create_variant(f"Bundle {name}", 10, stock=None)
            components = [create_variant(f"Component {name} {i}", 1) for i in range(2)]
            create_option(variant, "Option", [(item, 1) for item in components])

    def count_queries(expected_products):
        with CaptureQueriesContext(connection) as context:
            response = api_client.post_graphql(query, {"channel": channel_USD.slug})
        products = get_graphql_content(response)["data"]["products"]["edges"]
        assert len(products) == expected_products
        return len(context)

    create_bundles("A")
    # fill the caches that are shared by all requests
    count_queries(expected_products=3)

    # when
    single_bundle_queries = count_queries(expected_products=3)
    create_bundles("BCD")
    many_bundles_queries = count_queries(expected_products=12)

    # then
    assert many_bundles_queries == single_bundle_queries


def test_quantity_available_ignores_quantity_limits_per_customer(
    framed_print, query_variant, site_settings
):
    # given
    site_settings.limit_quantity_per_checkout = 40
    site_settings.save()
    for variant in [framed_print.variant, framed_print.small.variant]:
        variant.quantity_limit_per_customer = 2
        variant.save(update_fields=["quantity_limit_per_customer"])

    # when
    data = query_variant(framed_print.variant)

    # then
    assert data["quantityAvailable"] == 40


def test_quantity_available_when_all_options_are_optional(
    create_variant, create_option, query_variant, site_settings
):
    # given
    site_settings.limit_quantity_per_checkout = 40
    site_settings.save()
    variant = create_variant("Print", 100, stock=0)
    wrap = create_variant("Gift wrap", 5, stock=0)
    create_option(variant, "Wrapping", [(wrap, 1)], is_required=False)

    # when
    data = query_variant(variant)

    # then
    assert data["quantityAvailable"] == 40
    assert data["product"]["isAvailable"] is True


PRICING_QUERY = """
query Pricing($id: ID!, $channel: String!) {
  productVariant(id: $id, channel: $channel) {
    pricing {
      price {
        gross {
          amount
        }
      }
    }
    product {
      pricing {
        priceRange {
          start {
            gross {
              amount
            }
          }
          stop {
            gross {
              amount
            }
          }
        }
      }
    }
  }
}
"""


def test_pricing_shows_only_base_price(framed_print, api_client, channel_USD):
    # when
    data = run(
        api_client,
        PRICING_QUERY,
        {"id": variant_id(framed_print.variant), "channel": channel_USD.slug},
    )

    # then
    assert data["pricing"]["price"]["gross"]["amount"] == 100
    price_range = data["product"]["pricing"]["priceRange"]
    assert price_range["start"]["gross"]["amount"] == 100
    assert price_range["stop"]["gross"]["amount"] == 100
