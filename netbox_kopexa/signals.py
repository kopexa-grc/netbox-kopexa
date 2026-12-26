"""Notes changes down in the transaction that makes them. Never talks to Kopexa and
never keeps NetBox from saving."""

import logging

from dcim.models import DeviceBay, DeviceRole, DeviceType, Location, Manufacturer, Platform, Rack, Site
from django.db import transaction
from django.db.models.signals import post_delete, post_save
from virtualization.models import Cluster

from . import runner
from .models import PendingChange
from .scope import MODELS

log = logging.getLogger("netbox.plugins.netbox_kopexa")

TYPES = {model: type_ for type_, model in MODELS.items()}
SHARED = (Site, Location, Rack, DeviceRole, DeviceType, Manufacturer, Platform, Cluster)
"""A change here can concern any number of objects, so a full sync follows."""


def in_branch() -> bool:
    """Whether this happens in a branch of the plugin NetBox Branching: main has not
    changed then."""
    try:
        from netbox_branching.contextvars import active_branch
    except ImportError:
        return False
    return active_branch.get() is not None


def _queue():
    from .jobs import DELAY, queue

    queue(delay=DELAY)


def _note(sender, instance, *, created=False, deleted=False):
    try:
        with transaction.atomic():
            if in_branch() or not (connection := runner.active()):
                return
            type_ = TYPES.get(sender)
            if sender is DeviceBay:
                # It no longer says which device was in it, so everything is compared.
                if (created or deleted) and not instance.installed_device_id:
                    return
                wanted = connection.report_deleted if deleted else connection.report_changed
                type_, deleted = PendingChange.FULL, False
            elif deleted:
                wanted = connection.report_deleted and type_
            elif sender in SHARED:
                # A new one has nothing in it yet.
                if created or not connection.report_changed:
                    return
                wanted, type_ = True, PendingChange.FULL
            else:
                wanted = connection.report_created if created else connection.report_changed
            if not wanted:
                return
            if type_:
                PendingChange.objects.create(type=type_, object_id=instance.pk, deleted=deleted)
            transaction.on_commit(_queue, robust=True)
    except Exception:
        log.exception("Kopexa: could not note a change. The next full sync brings it.")


def saved(sender, instance, created, raw=False, **kwargs):
    if not raw:
        _note(sender, instance, created=created)


def deleted(sender, instance, **kwargs):
    _note(sender, instance, deleted=True)


def request_full(**kwargs):
    """After a branch was merged or taken back."""
    if not runner.active():
        return
    PendingChange.request_full()
    transaction.on_commit(_queue, robust=True)


for model in {*TYPES, *SHARED, DeviceBay}:
    post_save.connect(saved, sender=model, dispatch_uid=f"netbox_kopexa_saved_{model.__name__}")
for model in (*TYPES, DeviceBay):
    post_delete.connect(deleted, sender=model, dispatch_uid=f"netbox_kopexa_deleted_{model.__name__}")

try:
    from netbox_branching.signals import post_merge, post_revert
except ImportError:
    pass
else:
    post_merge.connect(request_full, dispatch_uid="netbox_kopexa_merge")
    post_revert.connect(request_full, dispatch_uid="netbox_kopexa_revert")
