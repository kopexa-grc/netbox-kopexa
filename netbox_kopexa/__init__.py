"""Syncs NetBox's inventory to Kopexa."""

from importlib.metadata import PackageNotFoundError, version

from django.core.exceptions import ImproperlyConfigured
from django.utils.translation import gettext_lazy as _
from netbox.plugins import PluginConfig

try:
    __version__ = version("netbox-kopexa")
except PackageNotFoundError:  # run from a checkout
    __version__ = "0.0.0"


class KopexaConfig(PluginConfig):
    name = "netbox_kopexa"
    verbose_name = "Kopexa"
    description = _("Syncs devices, virtual machines, clusters and sites to Kopexa")
    version = __version__
    author = "Kopexa GmbH"
    base_url = "kopexa"
    min_version = "4.5.0"
    max_version = "4.7.99"
    default_settings = {
        # False: this NetBox sends nothing. For copies such as staging.
        "enabled": True,
        "api_url": "https://api.kopexa.com",
        "app_url": "https://app.kopexa.com",
        "ca_bundle": None,
        # A file with the app's private key, instead of the encrypted one in the database.
        "private_key_file": None,
    }

    @classmethod
    def validate(cls, user_config, netbox_version):
        """A mistake here must not go unnoticed: a staging copy would write to the
        spaces of the real NetBox."""
        super().validate(user_config, netbox_version)
        if unknown := set(user_config) - set(cls.default_settings):
            raise ImproperlyConfigured(f"netbox_kopexa: unknown setting {', '.join(sorted(unknown))}")
        if not isinstance(user_config.get("enabled", True), bool):
            raise ImproperlyConfigured("netbox_kopexa: enabled must be True or False, without quotes")

    def ready(self):
        super().ready()
        from . import jobs, signals  # noqa: F401


config = KopexaConfig
