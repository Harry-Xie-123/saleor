from dataclasses import dataclass
from decimal import Decimal

import graphene

from ...discount import RewardValueType
from ...discount.models import Promotion
from ...graphql.tests.utils import get_graphql_content
from ...product.models import Product
from ...product.utils.variant_prices import update_discounted_prices_for_promotion
from ...warehouse.models import Stock

OPTION_FRAGMENT = """
fragment Option on ProductVariantBundleOption {
  id
  name
  isRequired
  items {
    id
    quantity
    variant {
      id
    }
  }
}
"""

OPTION_CREATE = (
    OPTION_FRAGMENT
    + """
mutation OptionCreate($variantId: ID!, $input: ProductVariantBundleOptionCreateInput!) {
  productVariantBundleOptionCreate(variantId: $variantId, input: $input) {
    option {
      ...Option
    }
    productVariant {
      id
      isBundle
      bundleOptions {
        id
      }
    }
    errors {
      field
      code
      message
    }
  }
}
"""
)

OPTION_UPDATE = (
    OPTION_FRAGMENT
    + """
mutation OptionUpdate($id: ID!, $input: ProductVariantBundleOptionUpdateInput!) {
  productVariantBundleOptionUpdate(id: $id, input: $input) {
    option {
      ...Option
    }
    productVariant {
      id
      isBundle
    }
    errors {
      field
      code
      message
    }
  }
}
"""
)

OPTION_DELETE = """
mutation OptionDelete($id: ID!) {
  productVariantBundleOptionDelete(id: $id) {
    option {
      id
      name
    }
    productVariant {
      id
      isBundle
    }
    errors {
      field
      code
      message
    }
  }
}
"""

CHECKOUT_FRAGMENT = """
fragment CheckoutDetails on Checkout {
  id
  isShippingRequired
  subtotalPrice {
    gross {
      amount
    }
  }
  totalPrice {
    gross {
      amount
    }
  }
  lines {
    id
    quantity
    requiresShipping
    variant {
      id
    }
    bundleSelections {
      option {
        id
      }
      item {
        id
        quantity
        variant {
          id
        }
      }
    }
    unitPrice {
      gross {
        amount
      }
    }
    undiscountedUnitPrice {
      amount
    }
    totalPrice {
      gross {
        amount
      }
    }
  }
}
"""

CHECKOUT_ERRORS = """
    errors {
      field
      code
      message
      variants
    }
"""

CHECKOUT_CREATE = (
    CHECKOUT_FRAGMENT
    + """
mutation CheckoutCreate($input: CheckoutCreateInput!) {
  checkoutCreate(input: $input) {
    checkout {
      ...CheckoutDetails
    }
"""
    + CHECKOUT_ERRORS
    + "}}"
)

CHECKOUT_LINES_ADD = (
    CHECKOUT_FRAGMENT
    + """
mutation CheckoutLinesAdd($id: ID!, $lines: [CheckoutLineInput!]!) {
  checkoutLinesAdd(id: $id, lines: $lines) {
    checkout {
      ...CheckoutDetails
    }
"""
    + CHECKOUT_ERRORS
    + "}}"
)

CHECKOUT_LINES_UPDATE = (
    CHECKOUT_FRAGMENT
    + """
mutation CheckoutLinesUpdate($id: ID!, $lines: [CheckoutLineUpdateInput!]!) {
  checkoutLinesUpdate(id: $id, lines: $lines) {
    checkout {
      ...CheckoutDetails
    }
"""
    + CHECKOUT_ERRORS
    + "}}"
)

CHECKOUT_LINES_DELETE = (
    CHECKOUT_FRAGMENT
    + """
mutation CheckoutLinesDelete($id: ID!, $linesIds: [ID!]!) {
  checkoutLinesDelete(id: $id, linesIds: $linesIds) {
    checkout {
      ...CheckoutDetails
    }
"""
    + CHECKOUT_ERRORS
    + "}}"
)

CHECKOUT_QUERY = (
    CHECKOUT_FRAGMENT
    + """
query Checkout($id: ID!) {
  checkout(id: $id) {
    ...CheckoutDetails
    lines {
      problems {
        __typename
        ... on CheckoutLineProblemInsufficientStock {
          availableQuantity
          variant {
            id
          }
        }
      }
    }
  }
}
"""
)

ORDER_FRAGMENT = """
fragment OrderDetails on Order {
  id
  status
  total {
    gross {
      amount
    }
  }
  lines {
    id
    quantity
    isBundle
    isShippingRequired
    productName
    unitPrice {
      gross {
        amount
      }
    }
    bundleComponents {
      id
      optionName
      productName
      variantName
      productSku
      quantity
      variant {
        id
      }
      unitPrice {
        amount
        currency
      }
    }
  }
}
"""

ORDER_CREATE_FROM_CHECKOUT = (
    ORDER_FRAGMENT
    + """
mutation OrderCreateFromCheckout($id: ID!) {
  orderCreateFromCheckout(id: $id) {
    order {
      ...OrderDetails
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
)

ORDER_QUERY = (
    ORDER_FRAGMENT
    + """
query Order($id: ID!) {
  order(id: $id) {
    ...OrderDetails
  }
}
"""
)


FULFILL = """
mutation Fulfill($order: ID!, $input: OrderFulfillInput!) {
  orderFulfill(order: $order, input: $input) {
    fulfillments {
      id
      status
      lines {
        id
        quantity
        bundleComponent {
          id
        }
      }
    }
    errors {
      field
      code
      orderLines
      warehouse
    }
  }
}
"""

FULFILLMENT_APPROVE = """
mutation Approve($id: ID!) {
  orderFulfillmentApprove(id: $id, notifyCustomer: false) {
    fulfillment {
      status
    }
    errors {
      field
      code
    }
  }
}
"""

FULFILLMENT_CANCEL = """
mutation CancelFulfillment($id: ID!, $input: FulfillmentCancelInput) {
  orderFulfillmentCancel(id: $id, input: $input) {
    order {
      status
    }
    errors {
      field
      code
    }
  }
}
"""

ORDER_CANCEL = """
mutation CancelOrder($id: ID!) {
  orderCancel(id: $id) {
    errors {
      field
      code
    }
  }
}
"""


LINE_UPDATE = """
mutation UpdateLine($id: ID!, $quantity: Int!) {
  orderLineUpdate(id: $id, input: { quantity: $quantity }) {
    orderLine {
      quantity
      unitPrice {
        gross {
          amount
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

LINE_DELETE = """
mutation DeleteLine($id: ID!) {
  orderLineDelete(id: $id) {
    errors {
      field
      code
    }
  }
}
"""

RETURN_PRODUCTS = (
    ORDER_FRAGMENT
    + """
mutation ReturnProducts($order: ID!, $input: OrderReturnProductsInput!) {
  orderFulfillmentReturnProducts(order: $order, input: $input) {
    returnFulfillment {
      status
      totalRefundedAmount {
        amount
      }
      lines {
        quantity
        bundleComponent {
          id
        }
      }
    }
    replaceOrder {
      ...OrderDetails
    }
    errors {
      field
      code
    }
  }
}
"""
)

DRAFT_ORDER_COMPLETE = """
mutation CompleteDraft($id: ID!) {
  draftOrderComplete(id: $id) {
    order {
      status
      total {
        gross {
          amount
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

ORDER_LINES_CREATE = (
    ORDER_FRAGMENT
    + """
mutation CreateLines($id: ID!, $input: [OrderLineCreateInput!]!) {
  orderLinesCreate(id: $id, input: $input) {
    order {
      ...OrderDetails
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
)

DRAFT_ORDER_CREATE = (
    ORDER_FRAGMENT
    + """
mutation CreateDraft($input: DraftOrderCreateInput!) {
  draftOrderCreate(input: $input) {
    order {
      ...OrderDetails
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
)

ORDER_FULFILLMENTS = """
query OrderFulfillments($id: ID!) {
  order(id: $id) {
    status
    lines {
      id
      quantityFulfilled
      quantityToFulfill
      bundleComponents {
        quantityFulfilled
      }
    }
    fulfillments {
      id
      status
      lines {
        id
        quantity
        orderLine {
          id
        }
        bundleComponent {
          id
        }
      }
    }
  }
}
"""


@dataclass
class BundleItem:
    id: str
    option_id: str
    variant: object
    quantity: int

    @property
    def selection(self):
        return {"optionId": self.option_id, "itemId": self.id}


def variant_id(variant):
    return graphene.Node.to_global_id("ProductVariant", variant.pk)


def warehouse_id(warehouse):
    return graphene.Node.to_global_id("Warehouse", warehouse.pk)


def item_input(variant, quantity=1):
    return {"variantId": variant_id(variant), "quantity": quantity}


def line_input(variant, items=(), quantity=1, **kwargs):
    line = {"variantId": variant_id(variant), "quantity": quantity, **kwargs}
    if items:
        line["bundleSelections"] = [item.selection for item in items]
    return line


def run(client, query, variables, permissions=()):
    """Run the mutation and return its data."""
    for permission in permissions:
        owner = client.app.permissions if client.app else client.user.user_permissions
        owner.add(permission)
    content = get_graphql_content(client.post_graphql(query, variables))
    (data,) = content["data"].values()
    return data


def assert_error(data, field, code):
    """Assert that there is exactly one error."""
    assert len(data["errors"]) == 1, data["errors"]
    error = data["errors"][0]
    assert (error["field"], error["code"]) == (field, code), error
    assert error["message"]
    return error


def get_stock(variant, warehouse=None):
    """Return the quantity and the allocated quantity, summed from all warehouses."""
    stocks = Stock.objects.filter(product_variant=variant)
    if warehouse:
        stocks = stocks.filter(warehouse=warehouse)
    return (
        sum(stock.quantity for stock in stocks),
        sum(stock.quantity_allocated for stock in stocks),
    )


def promote(variant, channel, percentage):
    """Create a catalogue promotion for the variant."""
    promotion = Promotion.objects.create(name="Sale")
    rule = promotion.rules.create(
        name="Rule",
        catalogue_predicate={"variantPredicate": {"ids": [variant_id(variant)]}},
        reward_value_type=RewardValueType.PERCENTAGE,
        reward_value=Decimal(percentage),
    )
    rule.channels.add(channel)
    rule.variants.add(variant)
    update_discounted_prices_for_promotion(Product.objects.all())
    return promotion
