"""Connecting this NetBox: key, app, installation, confirmation.

1. ``begin`` makes a key pair and the link to Kopexa. A person registers the app
   there, and the browser comes back with its ID (``registered``).
2. The person installs the app and chooses its spaces. The browser comes back with
   the ID of the installation (``installed``). That ID is no secret, so Kopexa has to
   confirm that this person may set it up. An app that was connected before is
   installed already: its installation is kept and tried first.
3. NetBox signs in, shows the spaces, and a person confirms. Before that, nothing of
   the inventory leaves NetBox: anybody can register a public key on an app of theirs.
"""

import time
from urllib.parse import urlsplit

import kopexa
from django.db import transaction
from django.urls import reverse

from . import client, links
from .models import Connection, PendingChange, SyncRecord, Target

STATE = "netbox_kopexa_state"
CONFIRMED = "netbox_kopexa_confirmed"
LOGO = "https://raw.githubusercontent.com/kopexa-grc/netbox-kopexa/main/.github/assets/app-logo.png"
VALID = 60 * 60
CONFIRMED_VALID = 30 * 60


def _absolute(request, name: str) -> str:
    return request.build_absolute_uri(reverse(f"plugins:netbox_kopexa:{name}"))


def current() -> Connection | None:
    return Connection.objects.first()


@transaction.atomic
def begin(request, *, again: bool = False) -> Connection:
    """A new attempt with a new key. ``again`` stops an active connection for it; its
    spaces, selections and records stay."""
    connection = Connection.objects.select_for_update().first() or Connection()
    if connection.status == Connection.Status.ACTIVE:
        if not again:
            return connection
        connection.status = Connection.Status.NEW
        connection.paused_until = None
    if client.setting("private_key_file"):
        connection.sealed_key, connection.public_key = "", client.load_key(connection).public_jwk
    else:
        connection.store_key(kopexa.AppKey.generate())
    connection.app_id = connection.problem = ""
    if not connection.records_app_id:
        connection.installation_id = ""
    connection.base_url = request.build_absolute_uri("/").rstrip("/")
    connection.save()
    request.session[STATE] = {"state": kopexa.new_state(), "until": time.time() + VALID}
    request.session.pop(CONFIRMED, None)
    return connection


def manifest(request, connection) -> kopexa.AppManifest:
    host = request.get_host().partition(":")[0]
    redirect = _absolute(request, "registered")
    parts = urlsplit(redirect)
    # Kopexa returns to https only, or to this very machine.
    returns = parts.scheme == "https" or parts.hostname in ("localhost", "127.0.0.1")
    return kopexa.AppManifest(
        name=f"NetBox {host}"[:34].rstrip(".- "),
        description="Syncs devices, virtual machines, clusters and sites from NetBox.",
        permissions={"assets": "write"},
        key=client.load_key(connection),
        homepage_url=links.SOURCE,
        logo_url=LOGO,
        redirect_url=redirect if returns else "",
        setup_url=_absolute(request, "installed"),
    )


def link(request, connection) -> str | None:
    """The link of the running attempt, or None if this browser started none."""
    kept = request.session.get(STATE)
    if not kept or kept["until"] < time.time():
        return None
    return manifest(request, connection).link(kept["state"], app_url=client.setting("app_url"))


def registered(request, connection) -> str | None:
    """Takes the app's ID from the return and says where in Kopexa to go on; None if
    nothing is left to do there. Raises InvalidInputError."""
    kept = request.session.pop(STATE, None)  # good for one return
    if not kept or kept["until"] < time.time():
        raise kopexa.InvalidInputError("no registration was started here", field="state")
    app_id = kopexa.read_registration(request.GET.urlencode(), state=kept["state"])
    connection.app_id = app_id
    if app_id != connection.records_app_id:
        connection.installation_id = ""
    connection.save(update_fields=["app_id", "installation_id"])
    if connection.installation_id:
        try:
            spaces(connection)
            confirm(request, connection)
            return None
        except kopexa.AuthenticationError:
            # Installed no more. The next installation has another ID.
            connection.installation_id = ""
            connection.save(update_fields=["installation_id"])
        except Exception:
            confirm(request, connection)
            return None  # the page of the spaces tries again and says what is wrong
    return client.setup(request, connection).start()


def confirm(request, connection) -> None:
    """From now on this session, and only this one, goes on with the setup."""
    request.session.cycle_key()
    request.session[CONFIRMED] = {
        "app_id": connection.app_id,
        "installation_id": connection.installation_id,
        "until": time.time() + CONFIRMED_VALID,
    }


def confirmed(request, connection) -> bool:
    kept = request.session.get(CONFIRMED)
    return bool(
        kept
        and connection.app_id
        and connection.installation_id
        and kept["app_id"] == connection.app_id
        and kept["installation_id"] == connection.installation_id
        and time.time() < kept["until"]
    )


def install_link(connection) -> str:
    return kopexa.install_link(connection.app_id, app_url=client.setting("app_url"))


def manage_link(connection) -> str | None:
    """Where a person gives the app more spaces or accepts a permission. Kopexa leads
    from its install page to an installation that exists."""
    return install_link(connection) if connection.app_id else None


def installed(request, connection) -> str | None:
    """Takes the installation's ID from the return once Kopexa confirms the person.
    Returns the link to Kopexa for somebody who comes without a proof."""
    if not connection.app_id:
        raise kopexa.InvalidInputError("no app is registered yet", field="app_id")
    if client.isolated():
        raise client.IsolatedError
    setup = client.setup(request, connection)
    if link := setup.finish(request.GET.urlencode()):
        return link
    connection.installation_id = setup.installation_id
    connection.save(update_fields=["installation_id"])
    setup.end()  # from here on ``confirmed`` answers, also for an ID typed by hand
    confirm(request, connection)
    return None


@transaction.atomic
def start(connection) -> None:
    """From here on the inventory goes to Kopexa."""
    if connection.records_app_id not in ("", connection.app_id):
        # Another app: to Kopexa, its assets are new ones.
        SyncRecord.objects.filter(target__connection=connection).delete()
    connection.records_app_id = connection.app_id
    connection.status, connection.problem = Connection.Status.ACTIVE, ""
    connection.save(update_fields=["records_app_id", "status", "problem"])
    connection.targets.update(started=True, unreachable=None)
    PendingChange.request_full()


def reinstalled(connection, installation_id: str) -> list[dict]:
    """Takes over the ID the same app got when it was installed again. Raises if Kopexa
    does not accept it, and changes nothing then."""
    old, connection.installation_id = connection.installation_id, installation_id
    try:
        found = spaces(connection)
    except Exception:
        connection.installation_id = old
        raise
    Connection.objects.filter(pk=connection.pk).update(
        installation_id=installation_id, problem="", paused_until=None
    )
    PendingChange.request_full()
    return found


def spaces(connection) -> list[dict]:
    """The spaces the app reaches. Short waits, because a person is looking on."""
    with client.connect(connection, timeout=(5, 15), max_wait=5, max_attempts=2) as api:
        return [{"name": s["name"], "title": s.get("displayName") or s["name"]} for s in api.spaces.list()]


@transaction.atomic
def set_targets(connection, chosen: list[dict]) -> list[Target]:
    """Keeps the settings of spaces that stay. Returns the new ones, which wait."""
    connection.targets.exclude(space__in=[space["name"] for space in chosen]).delete()
    new = []
    for space in chosen:
        target, created = Target.objects.update_or_create(
            connection=connection, space=space["name"], defaults={"space_name": space["title"][:255]}
        )
        if created:
            new.append(target)
    return new
