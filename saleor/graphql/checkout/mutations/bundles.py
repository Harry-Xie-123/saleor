from ....checkout.error_codes import CheckoutErrorCode
from ....checkout.fetch import CheckoutLineInfo
from ...product.bundle_selections import (
    BundleErrorCodes,
    bundle_error,
    validate_components_are_sellable,
)

CHECKOUT_BUNDLE_ERROR_CODES = BundleErrorCodes(
    selection_required=CheckoutErrorCode.BUNDLE_SELECTION_REQUIRED,
    invalid_selection=CheckoutErrorCode.INVALID_BUNDLE_SELECTION,
    unavailable_component=CheckoutErrorCode.UNAVAILABLE_VARIANT_IN_CHANNEL,
)


def validate_existing_bundle(line_info: CheckoutLineInfo):
    """Raise an error when the bundle from the line can no longer be purchased."""
    if line_info.bundle is None:
        return
    if not line_info.bundle.is_selection_valid:
        raise bundle_error(
            "The bundle has changed since it was added to the checkout. Remove the "
            "line and choose the items again.",
            CheckoutErrorCode.INVALID_BUNDLE_SELECTION,
            [line_info.variant.pk],
        )
    validate_components_are_sellable(line_info.bundle, CHECKOUT_BUNDLE_ERROR_CODES)
