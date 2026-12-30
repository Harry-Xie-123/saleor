# Configurable product bundles for Saleor

This branch adds bundles that buyers configure themselves. For example, a print is sold with a choice of size and frame: the choice changes the price, and stock is tracked for each real item.

It is an independent change on top of [Saleor](https://github.com/saleor/saleor) commit `30e9620` (22 December 2026). It is not part of an official Saleor release and has not been reviewed by the Saleor team. The idea comes from [this feature request](https://github.com/saleor/saleor/issues/1298).

## What it does

- **Configuration:** any product variant becomes a bundle once it has options, such as "Size" or "Frame". Options can be required or optional.
- **Checkout:** buyers choose one item per option. Lines with the same choices are merged, and lines that are no longer valid are reported as a problem.
- **Pricing:** the price is the base price plus the channel prices of the chosen items.
- **Stock:** the stock of the chosen items is checked, reserved and allocated, never the stock of the bundle itself.
- **Orders:** an order keeps a snapshot of the chosen items. Staff can also sell bundles through draft orders.
- **Fulfillment:** a bundle can be shipped, returned and refunded as a whole or one item at a time.

## Example

```graphql
mutation {
  productVariantBundleOptionCreate(
    variantId: "<print variant ID>"
    input: {
      name: "Frame"
      isRequired: true
      items: [
        { variantId: "<black frame ID>", quantity: 1 }
        { variantId: "<oak frame ID>", quantity: 1 }
      ]
    }
  ) {
    option { id items { id variant { name } } }
    errors { field code }
  }
}
```

```graphql
mutation {
  checkoutLinesAdd(
    id: "<checkout ID>"
    lines: [{
      variantId: "<print variant ID>"
      quantity: 1
      bundleSelections: [{ optionId: "<option ID>", itemId: "<item ID>" }]
    }]
  ) {
    checkout { lines { bundleSelections { item { variant { name } } } } }
    errors { field code }
  }
}
```

## Where to look

| Part | Files |
| --- | --- |
| Models and prices | `saleor/product/bundles.py`, `saleor/checkout/bundles.py` |
| Stock | `saleor/warehouse/` |
| Orders and fulfillment | `saleor/order/bundles.py`, `saleor/order/actions.py` |
| GraphQL API | `saleor/graphql/product/`, `saleor/graphql/checkout/`, `saleor/graphql/order/` |
| Tests | `saleor/tests/bundles/` |

Run the tests with `pytest saleor/tests/bundles --reuse-db`.

## Credits

Built by [Harry-Xie-123](https://github.com/Harry-Xie-123) with the assistance of Claude, an AI assistant. Saleor is licensed under the BSD 3-Clause License, see [LICENSE](LICENSE).
