import pytest

from ...discount import RewardType
from ...discount.models import Promotion, PromotionRule
from .utils import line_input, run, variant_id

CHECKOUT_LINES = """
query Checkout($id: ID!) {
  checkout(id: $id) {
    lines {
      isGift
      variant {
        id
      }
    }
  }
}
"""


@pytest.mark.parametrize("has_other_gift", [True, False])
def test_bundle_is_not_given_as_gift(
    has_other_gift,
    framed_print,
    create_variant,
    create_checkout,
    api_client,
    channel_USD,
):
    # given
    poster = create_variant("Poster", 30)
    pin = create_variant("Pin", 1)
    rule = PromotionRule.objects.create(
        name="Gift",
        promotion=Promotion.objects.create(name="Gift", type="order"),
        order_predicate={
            "discountedObjectPredicate": {"baseSubtotalPrice": {"range": {"gte": 20}}}
        },
        reward_type=RewardType.GIFT,
    )
    rule.channels.add(channel_USD)
    # the bundle is more expensive, so it would be the first choice
    rule.gifts.set(
        [framed_print.variant, pin] if has_other_gift else [framed_print.variant]
    )

    # when
    data = create_checkout([line_input(poster)])

    # then
    assert not data["errors"]
    lines = run(api_client, CHECKOUT_LINES, {"id": data["checkout"]["id"]})["lines"]
    gifts = [line["variant"]["id"] for line in lines if line["isGift"]]
    assert gifts == ([variant_id(pin)] if has_other_gift else [])
