from django.utils.translation import gettext_lazy as _
from netbox.plugins import PluginMenu, PluginMenuItem

VIEW = ["netbox_kopexa.view_connection"]
CHANGE = ["netbox_kopexa.change_connection"]

menu = PluginMenu(
    label="Kopexa",
    icon_class="mdi mdi-shield-check",
    groups=(
        (
            _("Inventory"),
            (
                PluginMenuItem(
                    link="plugins:netbox_kopexa:overview", link_text=_("Overview"), permissions=VIEW
                ),
                PluginMenuItem(link="plugins:netbox_kopexa:records", link_text=_("Assets"), permissions=VIEW),
            ),
        ),
        (
            _("Setup"),
            (
                PluginMenuItem(
                    link="plugins:netbox_kopexa:settings", link_text=_("Settings"), permissions=CHANGE
                ),
            ),
        ),
    ),
)
