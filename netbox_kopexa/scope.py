"""Which objects a target covers."""

from collections.abc import Iterable
from dataclasses import dataclass, field

from dcim.models import Device, DeviceRole, Location, Site
from django.db.models import F, Q
from virtualization.models import Cluster, VirtualMachine

from . import mapping as m

MODELS = {
    m.SITE: Site,
    m.LOCATION: Location,
    m.DEVICE: Device,
    m.CLUSTER: Cluster,
    m.VM: VirtualMachine,
}
FILTERS = ("roles", "tags", "tenants", "sites")

_RELATED = {
    m.SITE: ("tenant",),
    m.LOCATION: ("site", "tenant"),
    m.DEVICE: ("site", "rack", "role", "tenant", "platform", "device_type__manufacturer"),
    m.CLUSTER: ("_site", "type", "tenant"),
    m.VM: ("site", "role", "tenant", "platform"),
}


class Places:
    """The tree of locations, read once per run."""

    def __init__(self):
        rows = Location.objects.values_list("pk", "parent_id", "name", "site_id")
        self.rows = {pk: (parent, name, site) for pk, parent, name, site in rows}

    def line(self, pk: int | None) -> list[int]:
        """The location and everything above it, topmost first."""
        line = []
        while pk in self.rows and pk not in line:
            line.append(pk)
            pk = self.rows[pk][0]
        return line[::-1]

    def path(self, pk: int) -> str:
        return " / ".join(self.rows[step][1] for step in self.line(pk))


@dataclass
class Selection:
    """Primary keys by type, in the order they are sent."""

    places: Places
    keys: dict[str, list[int]] = field(default_factory=dict)

    def count(self) -> dict[str, int]:
        return {type_: len(keys) for type_, keys in self.keys.items()}

    def objects(self, type_: str, size: int = 500) -> Iterable:
        keys = self.keys[type_]
        query = MODELS[type_].objects.select_related(*_RELATED[type_])
        for start in range(0, len(keys), size):
            part = keys[start : start + size]
            found = {obj.pk: obj for obj in query.filter(pk__in=part)}
            yield from (found[pk] for pk in part if pk in found)


def _roles(roles) -> set[int]:
    """The roles with everything below them."""
    return {
        pk for role in roles for pk in role.get_descendants(include_self=True).values_list("pk", flat=True)
    }


def _filter(target) -> Q:
    """The target's filter, for devices as well as VMs."""
    chosen = {name: list(getattr(target, name).all()) for name in FILTERS}
    # A filter that lost its last entry matches nothing, see Target.restricted.
    if any(name in target.restricted and not chosen[name] for name in FILTERS):
        return Q(pk__in=[])
    query = Q()
    if target.mode == target.Mode.ROLE:
        query &= Q(role__in=_roles(chosen["roles"]))
    elif target.mode == target.Mode.TAG:
        query &= Q(tags__in=chosen["tags"])
    if target.mode != target.Mode.ROLE and (excluded := _roles(target.excluded_roles.all())):
        query &= Q(role__isnull=True) | ~Q(role__in=excluded)
    if chosen["tenants"]:
        query &= Q(tenant__in=chosen["tenants"])
    if chosen["sites"]:
        query &= Q(site__in=chosen["sites"])
    return query


def select(target, only: dict[str, set[int]] | None = None) -> Selection:
    """What the target covers, or the part of ``only`` it covers, with the places
    and clusters these devices and VMs are in."""
    query = _filter(target)
    machines = {}
    for type_ in (m.DEVICE, m.VM):
        rows = MODELS[type_].objects.filter(query)
        if only is not None:
            rows = rows.filter(pk__in=only.get(type_, ()))
        known = target.records.filter(type=type_, exists=True).values("object_id")
        # Planned objects wait, unless Kopexa has them already or somebody said what
        # they are there.
        if "planned" not in target.connection.statuses:
            rows = rows.filter(~Q(status="planned") | Q(pk__in=known))
        if type_ == m.DEVICE:
            fields = ("pk", "cluster_id", "location_id", "site_id")
            # A chassis goes before the devices in its bays.
            order = (F("parent_bay__device").asc(nulls_first=True), "pk")
        else:
            fields, order = ("pk", "cluster_id", "site_id"), ("pk",)
        machines[type_] = list(rows.order_by(*order).values_list(*fields).distinct())

    places = Places()
    clusters = {row[1] for rows in machines.values() for row in rows if row[1]}
    cluster_rows = list(
        Cluster.objects.filter(pk__in=clusters).order_by("pk").values_list("pk", "_location_id", "_site_id")
    )
    locations, sites = set(), {row[-1] for rows in machines.values() for row in rows}
    for location, site in [row[2:] for row in machines[m.DEVICE]] + [row[1:] for row in cluster_rows]:
        locations.update(places.line(location))
        sites.add(site)
    depth = {pk: len(places.line(pk)) for pk in locations}
    return Selection(
        places,
        {
            m.SITE: sorted(sites - {None}),
            m.LOCATION: sorted(locations, key=lambda pk: (depth[pk], pk)),
            m.DEVICE: [row[0] for row in machines[m.DEVICE]],
            m.CLUSTER: [row[0] for row in cluster_rows],
            m.VM: [row[0] for row in machines[m.VM]],
        },
    )


def role_line(pk: int | None, parents: dict[int, int | None]) -> Iterable[int]:
    """A role and the roles above it."""
    seen = set()
    while pk is not None and pk not in seen:
        seen.add(pk)
        yield pk
        pk = parents.get(pk)


def role_parents() -> dict[int, int | None]:
    return dict(DeviceRole.objects.values_list("pk", "parent_id"))
