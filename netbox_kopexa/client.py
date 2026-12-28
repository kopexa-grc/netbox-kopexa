"""The way to Kopexa: settings to client, failures to words."""

import logging
from pathlib import Path

import kopexa
from django.conf import settings
from django.utils.translation import gettext_lazy as _
from netbox.plugins import get_plugin_config
from utilities.proxy import resolve_proxies

from . import crypto

logger = logging.getLogger("netbox.plugins.netbox_kopexa")

PROBLEMS = {
    "key": _("Can't decrypt the stored key. SECRET_KEY may have changed. Please reconnect."),
    "clock": _("The server clock is wrong. Login to Kopexa fails until it is corrected."),
    "login": _("Kopexa rejected the login. The app may have been uninstalled or its key revoked."),
    "permission": _("The app is missing write access to assets. Approve the permission in Kopexa."),
    "space": _("The app no longer has access to one of the spaces."),
    "network": _("Can't reach Kopexa. Check your network, proxy and certificates."),
    "server": _("Kopexa returned an error. The plugin will retry automatically."),
    "busy": _("Rate limit reached. The plugin will retry automatically."),
    "settings": _("The plugin is not configured correctly. See the NetBox log for details."),
    "isolated": _("Sync is disabled because ISOLATED_DEPLOYMENT is set."),
    "refused": _("Kopexa rejected the request. See the job log for details."),
    "unexpected": _("The sync failed. See the job log for details."),
}
PAUSING = {"key", "clock", "login", "permission", "settings"}
"""Trying again at once is useless: a person has to act."""


def setting(name: str):
    return get_plugin_config("netbox_kopexa", name)


def isolated() -> bool:
    return bool(getattr(settings, "ISOLATED_DEPLOYMENT", False))


def may_send() -> bool:
    return setting("enabled") and not isolated()


class IsolatedError(Exception):
    """NetBox was told to stay away from the internet."""


def load_key(connection) -> kopexa.AppKey:
    if path := setting("private_key_file"):
        try:
            return kopexa.AppKey.load(Path(path).read_bytes())
        except (OSError, ValueError, kopexa.KopexaError) as error:
            raise kopexa.ConfigurationError(f"private_key_file: {type(error).__name__}") from error
    return kopexa.AppKey.load(crypto.unseal(connection.sealed_key, settings.SECRET_KEY))


def network() -> dict:
    """How to reach Kopexa."""
    url = setting("api_url")
    # netbox-docker names both schemes even without a proxy, with None as the address.
    proxies = resolve_proxies(url=url, context={"client": "netbox_kopexa"}) or {}
    return {
        "api_url": url,
        "ca_bundle": setting("ca_bundle"),
        "proxies": {scheme: address for scheme, address in proxies.items() if address} or None,
    }


def connect(connection, **options) -> kopexa.Kopexa:
    if isolated():
        raise IsolatedError
    return kopexa.Kopexa(
        app_id=connection.app_id,
        installation_id=connection.installation_id,
        private_key=load_key(connection),
        **network(),
        **options,
    )


def setup(request, connection) -> kopexa.AppSetup:
    """Lets Kopexa confirm the person of this request."""
    return kopexa.AppSetup(
        app_id=connection.app_id,
        private_key=load_key(connection),
        session=request.session,
        app_url=setting("app_url"),
        **network(),
    )


def problem(error: Exception) -> str:
    """The code of a failure in PROBLEMS."""
    if isinstance(error, IsolatedError):
        return "isolated"
    if isinstance(error, crypto.Unreadable):
        return "key"
    if isinstance(error, kopexa.AuthenticationError):
        return "clock" if abs(error.clock_skew or 0) > 30 else "login"
    for kind, code in (
        (kopexa.ConfigurationError, "settings"),
        (kopexa.PermissionDeniedError, "permission"),
        (kopexa.NotFoundError, "space"),
        (kopexa.RateLimitError, "busy"),
        (kopexa.ServerError, "server"),
        (kopexa.UncertainError, "server"),
        (kopexa.ConnectionError, "network"),
        (kopexa.KopexaError, "refused"),
    ):
        if isinstance(error, kind):
            return code
    return "unexpected"


def explain(error: Exception):
    """The text for the person at the screen; the details go to NetBox's log."""
    code = problem(error)
    logger.warning("%s: %s: %s", code, type(error).__name__, error)
    return PROBLEMS[code]
