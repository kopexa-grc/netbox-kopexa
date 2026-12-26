"""One run of the sync: what is due, for every target, and what became of it."""

from datetime import timedelta

import kopexa
from django.utils import timezone

from . import client
from .models import Connection, PendingChange, Target
from .scope import MODELS
from .sync import Syncer

PAUSE = timedelta(hours=1)


def active() -> Connection | None:
    """The connection, if this NetBox may send."""
    if not client.may_send():
        return None
    return Connection.objects.filter(status=Connection.Status.ACTIVE).first()


def due(connection: Connection) -> bool:
    if connection.paused:
        return False
    if connection.full_due or PendingChange.objects.exists():
        return True
    # Is a space back that Kopexa refused?
    return connection.targets.filter(started=True, unreachable__lte=timezone.now() - PAUSE).exists()


def run(connection: Connection, log, *, api=None) -> None:
    """Raises what stopped it, after noting it down for the pages."""
    started = timezone.now()
    rows = list(PendingChange.objects.values_list("pk", "type", "object_id", "deleted"))
    full = connection.full_due or any(row[1] == PendingChange.FULL for row in rows)
    lost = None
    try:
        api = api or client.connect(connection)
        for target in connection.targets.filter(started=True):
            try:
                _target(target, api, log, full or bool(target.unreachable), rows)
                if target.unreachable:
                    Target.objects.filter(pk=target.pk).update(unreachable=None)
            except kopexa.NotFoundError as error:
                # One space is gone; the others go on.
                log.error(f"{target}: not reachable")
                Target.objects.filter(pk=target.pk).update(unreachable=timezone.now())
                lost = error
    except Exception as error:
        code = client.problem(error)
        changes = {"problem": code, "last_run": started}
        if code in client.PAUSING:
            changes["paused_until"] = timezone.now() + PAUSE
        Connection.objects.filter(pk=connection.pk).update(**changes)
        raise
    for start in range(0, len(rows), 5000):
        part = PendingChange.objects.filter(pk__in=[row[0] for row in rows[start : start + 5000]])
        # Nothing refers to these rows. delete() would run NetBox's signals for each one.
        part._raw_delete(part.db)
    changes = {"last_run": started, "paused_until": None, "problem": "space" if lost else ""}
    if full:
        changes["last_full"] = started
    Connection.objects.filter(pk=connection.pk).update(**changes)


def _target(target, api, log, full: bool, rows) -> None:
    syncer = Syncer(target, api, log)
    if full:
        count = syncer.full()
    else:
        changed = {type_: set() for type_ in MODELS}
        for _, type_, object_id, deleted in rows:
            if not deleted and type_ in changed:
                changed[type_].add(object_id)
        count = syncer.changes(changed, deleted=any(row[3] for row in rows))
    summary = ", ".join(
        f"{name.removeprefix('UPSERT_OUTCOME_').lower()}: {number}" for name, number in count.items()
    )
    log.info(f"{target}, {'full sync' if full else 'changes'}: {summary or 'nothing to do'}")
