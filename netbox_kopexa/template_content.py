from netbox.plugins import PluginTemplateExtension

from . import messages_for
from .mapping import TYPES
from .models import SyncRecord


class Panel(PluginTemplateExtension):
    """Shows on an object's page what Kopexa has of it."""

    models = list(TYPES)

    def left_page(self):
        if not self.context["request"].user.has_perm("netbox_kopexa.view_connection"):
            return ""
        obj = self.context["object"]
        rows = list(
            SyncRecord.objects.filter(type=obj._meta.label_lower, object_id=obj.pk).select_related("target")
        )
        if not rows:
            return ""
        for row in rows:
            row.reason = messages_for.reason(row, obj)
        return self.render("netbox_kopexa/panel.html", extra_context={"rows": rows})


template_extensions = [Panel]
