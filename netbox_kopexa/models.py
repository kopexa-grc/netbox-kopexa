"""The plugin's own tables. Plain models: no change log, no API, no export, so the
key and the technical rows appear nowhere else in NetBox."""

from datetime import timedelta

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from . import crypto


class Connection(models.Model):
    """The one connection of this NetBox to Kopexa."""

    class Status(models.TextChoices):
        NEW = "new", _("Being set up")
        ACTIVE = "active", _("Active")

    class Interval(models.IntegerChoices):
        H6 = 6, _("Every 6 hours")
        H12 = 12, _("Every 12 hours")
        DAY = 24, _("Every day")
        WEEK = 168, _("Every week")

    status = models.CharField(max_length=10, choices=Status, default=Status.NEW)
    app_id = models.CharField(max_length=20, blank=True)
    installation_id = models.CharField(max_length=100, blank=True)
    sealed_key = models.TextField(blank=True)
    records_app_id = models.CharField(max_length=20, blank=True)
    """The app the records belong to. Kopexa keeps each app's assets apart."""
    public_key = models.JSONField(default=dict)
    base_url = models.CharField(max_length=255, blank=True)
    """Where people reach this NetBox, for links. Jobs know no request."""

    report_created = models.BooleanField(_("New objects"), default=True)
    report_changed = models.BooleanField(_("Changed objects"), default=True)
    report_deleted = models.BooleanField(_("Deleted objects"), default=True)
    interval = models.PositiveSmallIntegerField(_("Full sync"), choices=Interval, default=Interval.DAY)
    dispose_deleted = models.BooleanField(_("Mark deleted objects as disposed in Kopexa"), default=True)

    statuses = models.JSONField(default=dict)
    """Status in Kopexa by status in NetBox: {"offline": "OUT_OF_ORDER"}. What is missing
    changes nothing in Kopexa."""

    last_full = models.DateTimeField(null=True, blank=True)
    last_run = models.DateTimeField(null=True, blank=True)
    problem = models.CharField(max_length=30, blank=True)
    """Code of the last failure, see client.PROBLEMS. Empty: the last run was fine."""
    paused_until = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = _("Kopexa connection")
        verbose_name_plural = _("Kopexa connections")

    def __str__(self):
        return "Kopexa"

    def get_absolute_url(self):
        return reverse("plugins:netbox_kopexa:overview")

    def store_key(self, key):
        self.sealed_key = crypto.seal(key.private_pem, settings.SECRET_KEY)
        self.public_key = key.public_jwk

    @property
    def paused(self) -> bool:
        return bool(self.paused_until and self.paused_until > timezone.now())

    @property
    def full_due(self) -> bool:
        if not self.last_full:
            return True
        return self.last_full + timedelta(hours=self.interval) <= timezone.now()


class Target(models.Model):
    """One space of Kopexa and what goes there."""

    class Mode(models.TextChoices):
        ALL = "all", _("Everything")
        ROLE = "role", _("By role")
        TAG = "tag", _("By tag")

    connection = models.ForeignKey(Connection, models.CASCADE, related_name="targets")
    space = models.CharField(max_length=100)
    space_name = models.CharField(max_length=255)
    mode = models.CharField(_("What to sync"), max_length=10, choices=Mode, default=Mode.ALL)
    roles = models.ManyToManyField(
        "dcim.DeviceRole", verbose_name=_("Only these roles"), blank=True, related_name="+"
    )
    excluded_roles = models.ManyToManyField(
        "dcim.DeviceRole", verbose_name=_("Exclude roles"), blank=True, related_name="+"
    )
    tags = models.ManyToManyField("extras.Tag", verbose_name=_("Tags"), blank=True, related_name="+")
    tenants = models.ManyToManyField(
        "tenancy.Tenant", verbose_name=_("Tenants"), blank=True, related_name="+"
    )
    sites = models.ManyToManyField("dcim.Site", verbose_name=_("Sites"), blank=True, related_name="+")
    restricted = models.JSONField(default=list)
    """Which filters were set. If somebody deletes the last tag or site of a filter in
    NetBox, the filter must match nothing instead of everything."""
    kinds = models.JSONField(default=dict)
    """Kind for new devices by role: {"role id": "SERVER"}."""

    group = models.CharField(_("Main group"), max_length=255, blank=True)
    """Name of the asset everything from NetBox hangs below. Empty: none."""

    started = models.BooleanField(default=False)
    """Nothing goes to a space before a person has seen the selection and started it."""
    read_back = models.DateTimeField(null=True, blank=True)
    """When the records were last completed from what Kopexa has."""

    unreachable = models.DateTimeField(null=True, blank=True)
    """When Kopexa last refused this space, for example because it was taken out of the
    app. Once it is back, a full sync catches up on what was missed."""

    held_back = models.PositiveIntegerField(default=0)
    """Objects the brake kept from being disposed of. 0: none."""
    release_brake = models.BooleanField(default=False)

    class Meta:
        verbose_name = _("Kopexa space")
        verbose_name_plural = _("Kopexa spaces")
        constraints = [
            models.UniqueConstraint(fields=["connection", "space"], name="netbox_kopexa_target_space")
        ]

    def __str__(self):
        return self.space_name

    def get_absolute_url(self):
        return reverse("plugins:netbox_kopexa:target", args=[self.pk])


class SyncRecord(models.Model):
    """What Kopexa holds of one object in one space."""

    class State(models.TextChoices):
        SENT = "sent", _("Waiting for Kopexa")
        SYNCED = "synced", _("Synced")
        REJECTED = "rejected", _("Rejected")
        OUT = "out", _("No longer selected")
        GONE = "gone", _("Deleted in NetBox")
        DISPOSED = "disposed", _("Disposed")

    target = models.ForeignKey(Target, models.CASCADE, related_name="records")
    type = models.CharField(max_length=50)
    object_id = models.PositiveBigIntegerField()
    external_id = models.CharField(max_length=60)
    label = models.CharField(max_length=255)
    kind = models.CharField(max_length=100)
    exists = models.BooleanField(default=False)
    """Whether Kopexa has the asset. A rejected record may never have arrived."""
    uncertain = models.BooleanField(default=False)
    """It was sent, but no answer said whether Kopexa has it."""
    disposed = models.BooleanField(default=False)
    """Kopexa has it as disposed. The state can say something else after a rejection."""
    internal_id = models.CharField(max_length=255, blank=True)
    """The inventory number the asset has in Kopexa."""
    status = models.CharField(max_length=20, blank=True)
    """The status last sent because of Connection.statuses. Sent again only when it is
    another one, or a sync would undo what people set in Kopexa."""
    sent = models.JSONField(default=list)
    """The fields that were sent with a value."""
    state = models.CharField(max_length=10, choices=State, default=State.SYNCED)
    rejection = models.CharField(max_length=60, blank=True)
    field = models.CharField(max_length=100, blank=True)
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("Kopexa asset")
        verbose_name_plural = _("Kopexa assets")
        ordering = ["type", "label", "pk"]
        constraints = [
            models.UniqueConstraint(fields=["target", "type", "external_id"], name="netbox_kopexa_record_key")
        ]
        indexes = [
            models.Index(fields=["type", "object_id"], name="netbox_kopexa_record_object"),
            models.Index(
                fields=["target", "internal_id"],
                name="netbox_kopexa_record_number",
                condition=~Q(internal_id=""),
            ),
        ]

    was_uncertain = False
    was_internal_id = ""
    """Only while a batch is under way."""

    def __str__(self):
        return self.label

    @property
    def color(self) -> str:
        return {"synced": "green", "rejected": "red", "gone": "orange"}.get(self.state, "gray")


class PendingChange(models.Model):
    """An object to report soon, or the wish for a full sync. One row per event: a job
    deletes exactly the rows it read once it is done, so neither a change that arrives
    while it runs nor a killed worker loses anything. Always a new row, never an update:
    a shared row would make people who save something in NetBox wait for each other."""

    FULL = "full"

    type = models.CharField(max_length=50)
    object_id = models.PositiveBigIntegerField()
    deleted = models.BooleanField(default=False)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = _("Pending change")
        verbose_name_plural = _("Pending changes")

    @classmethod
    def request_full(cls):
        cls.objects.create(type=cls.FULL, object_id=0)
