from collections import defaultdict
from collections.abc import Iterable

from ....product.models import ProductVariantBundleItem, ProductVariantBundleOption
from ...core.dataloaders import DataLoader


class BundleOptionsByVariantIdLoader(DataLoader[int, list[ProductVariantBundleOption]]):
    """Load options with prefetched items, variants and their channel listings."""

    context_key = "bundle_options_by_variant"

    def batch_load(self, keys: Iterable[int]):
        options = (
            ProductVariantBundleOption.objects.using(self.database_connection_name)
            .filter(variant_id__in=keys)
            .prefetch_related("items__variant__channel_listings__channel")
        )
        options_map: dict[int, list[ProductVariantBundleOption]] = defaultdict(list)
        for option in options:
            options_map[option.variant_id].append(option)
        return [options_map[key] for key in keys]


class BundleItemsByOptionIdLoader(DataLoader[int, list[ProductVariantBundleItem]]):
    context_key = "bundle_items_by_option"

    def batch_load(self, keys: Iterable[int]):
        items = ProductVariantBundleItem.objects.using(
            self.database_connection_name
        ).filter(option_id__in=keys)
        items_map: dict[int, list[ProductVariantBundleItem]] = defaultdict(list)
        for item in items:
            items_map[item.option_id].append(item)
        return [items_map[key] for key in keys]
