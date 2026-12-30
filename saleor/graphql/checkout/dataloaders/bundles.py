from collections import defaultdict
from collections.abc import Iterable
from typing import NamedTuple
from uuid import UUID

from ....checkout.bundles import BundleInfo, fetch_bundles_for_lines
from ....checkout.models import CheckoutLineBundleSelection
from ...core.dataloaders import DataLoader


class BundleLineKey(NamedTuple):
    pk: UUID
    variant_id: int
    channel_id: int


class BundleInfoByCheckoutLineLoader(DataLoader[BundleLineKey, BundleInfo | None]):
    context_key = "bundle_info_by_checkout_line"

    def batch_load(self, keys: Iterable[BundleLineKey]):
        lines_by_channel: dict[int, list[BundleLineKey]] = defaultdict(list)
        for key in keys:
            lines_by_channel[key.channel_id].append(key)

        bundles: dict[UUID, BundleInfo] = {}
        for channel_id, lines in lines_by_channel.items():
            bundles.update(
                fetch_bundles_for_lines(
                    lines, channel_id, self.database_connection_name
                )
            )
        return [bundles.get(key.pk) for key in keys]


class BundleSelectionsByCheckoutLineIdLoader(
    DataLoader[UUID, list[CheckoutLineBundleSelection]]
):
    context_key = "bundle_selections_by_checkout_line"

    def batch_load(self, keys: Iterable[UUID]):
        selections = (
            CheckoutLineBundleSelection.objects.using(self.database_connection_name)
            .filter(line_id__in=keys)
            .select_related("option", "item")
        )
        selections_map: dict[UUID, list[CheckoutLineBundleSelection]] = defaultdict(
            list
        )
        for selection in selections:
            selections_map[selection.line_id].append(selection)
        return [selections_map[key] for key in keys]
