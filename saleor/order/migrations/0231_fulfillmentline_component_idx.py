from django.contrib.postgres.indexes import BTreeIndex
from django.contrib.postgres.operations import AddIndexConcurrently
from django.db import migrations
from django.db.models import Q


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ("order", "0230_order_line_bundle_components"),
    ]

    operations = [
        AddIndexConcurrently(
            model_name="fulfillmentline",
            index=BTreeIndex(
                fields=["bundle_component"],
                name="fulfillmentline_component_idx",
                condition=Q(bundle_component__isnull=False),
            ),
        ),
    ]
