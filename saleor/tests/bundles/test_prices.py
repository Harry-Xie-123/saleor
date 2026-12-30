import pytest

from ...discount import DiscountValueType, VoucherType
from ...product.models import ProductVariantChannelListing
from .utils import OPTION_UPDATE, line_input, promote, run

ADD_PROMO_CODE = """
mutation AddPromoCode($id: ID!, $code: String!) {
  checkoutAddPromoCode(id: $id, promoCode: $code) {
    checkout {
      discount {
        amount
      }
      totalPrice {
        gross {
          amount
        }
      }
      lines {
        unitPrice {
          gross {
            amount
          }
        }
      }
    }
    errors {
      field
      code
    }
  }
}
"""


def get_prices(data):
    assert not data["errors"]
    return [line["unitPrice"]["gross"]["amount"] for line in data["checkout"]["lines"]]


def test_price_is_sum_of_base_and_components(framed_print, create_checkout):
    # given
    bundle = framed_print

    # when
    data = create_checkout(
        [
            line_input(bundle.variant, [bundle.small, bundle.black], quantity=2),
            line_input(bundle.variant, [bundle.large, bundle.oak, bundle.wrap]),
        ]
    )

    # then
    # 100 + 20 + 2 * 15 and 100 + 35 + 40 + 5
    assert get_prices(data) == [150, 180]
    first_line, _ = data["checkout"]["lines"]
    assert first_line["undiscountedUnitPrice"]["amount"] == 150
    assert first_line["totalPrice"]["gross"]["amount"] == 300
    assert data["checkout"]["subtotalPrice"]["gross"]["amount"] == 480


def test_price_uses_current_prices_of_components(
    framed_print, create_checkout, add_lines, channel_USD
):
    # given
    bundle = framed_print
    items = [bundle.small, bundle.black]
    checkout = create_checkout([line_input(bundle.variant, items)])["checkout"]
    ProductVariantChannelListing.objects.filter(
        variant=bundle.small.variant, channel=channel_USD
    ).update(price_amount=30, discounted_price_amount=30)

    # when
    data = add_lines(checkout, [line_input(bundle.variant, items)])

    # then
    assert get_prices(data) == [160]


def test_promotions_of_components_are_ignored(
    framed_print, create_checkout, channel_USD
):
    # given
    bundle = framed_print
    promote(bundle.small.variant, channel_USD, 50)

    # when
    data = create_checkout(
        [
            line_input(bundle.variant, [bundle.small, bundle.black]),
            line_input(bundle.small.variant),
        ]
    )

    # then
    assert get_prices(data) == [150, 10]


def test_promotion_of_bundle_reduces_only_base_price(
    framed_print, create_checkout, channel_USD
):
    # given
    bundle = framed_print
    promote(bundle.variant, channel_USD, 10)

    # when
    data = create_checkout(
        [line_input(bundle.variant, [bundle.small, bundle.black], quantity=2)]
    )

    # then
    assert get_prices(data) == [140]
    (line,) = data["checkout"]["lines"]
    assert line["undiscountedUnitPrice"]["amount"] == 150
    assert line["totalPrice"]["gross"]["amount"] == 280


def test_voucher_for_entire_order_includes_components(
    framed_print, create_checkout, voucher, api_client, channel_USD
):
    # given
    bundle = framed_print
    voucher.discount_value_type = DiscountValueType.PERCENTAGE
    voucher.save(update_fields=["discount_value_type"])
    voucher.channel_listings.update(discount_value=10)
    checkout = create_checkout(
        [line_input(bundle.variant, [bundle.small, bundle.black], quantity=2)]
    )["checkout"]

    # when
    data = run(api_client, ADD_PROMO_CODE, {"id": checkout["id"], "code": voucher.code})

    # then
    assert not data["errors"]
    assert data["checkout"]["discount"]["amount"] == 30
    assert data["checkout"]["totalPrice"]["gross"]["amount"] == 270


def test_voucher_for_specific_product_includes_components(
    framed_print, create_checkout, voucher, api_client
):
    # given
    bundle = framed_print
    voucher.type = VoucherType.SPECIFIC_PRODUCT
    voucher.discount_value_type = DiscountValueType.PERCENTAGE
    voucher.save(update_fields=["type", "discount_value_type"])
    voucher.channel_listings.update(discount_value=10)
    voucher.products.add(bundle.variant.product)
    checkout = create_checkout(
        [
            line_input(bundle.variant, [bundle.small, bundle.black]),
            line_input(bundle.small.variant),
        ]
    )["checkout"]

    # when
    data = run(api_client, ADD_PROMO_CODE, {"id": checkout["id"], "code": voucher.code})

    # then
    assert get_prices(data) == [135, 20]


def test_custom_price_replaces_entire_price(
    framed_print, create_checkout, app_api_client, permission_handle_checkouts
):
    # given
    bundle = framed_print
    app_api_client.app.permissions.add(permission_handle_checkouts)

    # when
    data = create_checkout(
        [line_input(bundle.variant, [bundle.small, bundle.black], price=99)],
        client=app_api_client,
    )

    # then
    assert get_prices(data) == [99]


def test_price_is_kept_in_order(framed_print, create_order, channel_USD):
    # given
    bundle = framed_print
    promote(bundle.variant, channel_USD, 10)

    # when
    order = create_order(
        [line_input(bundle.variant, [bundle.small, bundle.black], quantity=2)]
    )

    # then
    (line,) = order["lines"]
    assert line["unitPrice"]["gross"]["amount"] == 140
    assert order["total"]["gross"]["amount"] == 280


@pytest.mark.parametrize("place_order", [False, True])
def test_price_uses_updated_quantity_of_component(
    place_order,
    framed_print,
    create_checkout,
    query_checkout,
    create_order_from_checkout,
    staff_api_client,
    permission_manage_products,
):
    # given
    bundle = framed_print
    checkout = create_checkout(
        [line_input(bundle.variant, [bundle.small, bundle.black], quantity=2)]
    )["checkout"]

    # when
    data = run(
        staff_api_client,
        OPTION_UPDATE,
        {
            "id": bundle.black.option_id,
            "input": {"updateItems": [{"id": bundle.black.id, "quantity": 3}]},
        },
        [permission_manage_products],
    )

    # then
    assert not data["errors"]
    if place_order:
        data = create_order_from_checkout(checkout)
        assert not data["errors"]
        (line,) = data["order"]["lines"]
        assert [part["quantity"] for part in line["bundleComponents"]] == [1, 3]
    else:
        (line,) = query_checkout(checkout)["lines"]
        assert not line["problems"]
    assert line["unitPrice"]["gross"]["amount"] == 165
