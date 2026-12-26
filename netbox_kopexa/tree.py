"""What an object depends on: its parents in Kopexa. A parent takes over the highest
protection need of its children, so a VM hangs below its host and the host below its room."""

from collections import defaultdict
from collections.abc import Iterable

from dcim.models import Device, DeviceBay

from . import mapping as m
from .scope import MODELS, Selection

MAX_PARENTS = 200
"""Kopexa takes no more per asset."""

GROUP_KEY = {"externalType": m.GROUP, "externalId": m.GROUP_ID}


class Tree:
    def __init__(self, target, selection: Selection, known: Iterable[tuple[str, int]] = ()):
        self.places = selection.places
        self.grouped = bool(target.group)
        self.covered = {type_: set(keys) for type_, keys in selection.keys.items()}
        """What Kopexa has or gets in this run. Nothing else can be a parent."""
        for type_, pk in known:
            if type_ in self.covered:
                self.covered[type_].add(pk)

    def parents(self, type_: str, objects: list) -> dict[int, list[dict]]:
        """The keys of the direct parents by primary key of the object."""
        wanted = {obj.pk: self._place(type_, obj) for obj in objects}
        if type_ == m.DEVICE:
            bays = DeviceBay.objects.filter(installed_device__in=list(wanted))
            for pk, chassis in bays.values_list("installed_device_id", "device_id"):
                wanted[pk] += self._if_covered(m.DEVICE, chassis)
        elif type_ == m.CLUSTER:
            hosts = defaultdict(list)
            rows = Device.objects.filter(cluster__in=list(wanted)).order_by("pk")
            for pk, cluster in rows.values_list("pk", "cluster_id"):
                hosts[cluster] += self._if_covered(m.DEVICE, pk)
            # Without hosts the cluster stands where NetBox says it is.
            wanted |= {pk: found for pk, found in hosts.items() if found}
        elif type_ == m.VM:
            for obj in objects:
                on = self._if_covered(m.DEVICE, obj.device_id) + self._if_covered(m.CLUSTER, obj.cluster_id)
                wanted[obj.pk] = on or wanted[obj.pk]
        keys = self._keys(pair for pairs in wanted.values() for pair in pairs)
        top = [GROUP_KEY] if self.grouped else []
        return {pk: [keys[pair] for pair in pairs if pair in keys] or top for pk, pairs in wanted.items()}

    def drop(self, type_: str, pks: Iterable[int]) -> None:
        """Kopexa did not take these, so the next step up takes their place."""
        self.covered[type_].difference_update(pks)

    def _if_covered(self, type_: str, pk: int | None) -> list[tuple[str, int]]:
        return [(type_, pk)] if pk in self.covered[type_] else []

    def _place(self, type_: str, obj) -> list[tuple[str, int]]:
        """The nearest location that is in Kopexa, else the site."""
        if type_ == m.SITE:
            return []
        site, location = obj._site_id if type_ == m.CLUSTER else obj.site_id, None
        if type_ == m.LOCATION:
            location = obj.parent_id
        elif type_ == m.DEVICE:
            location = obj.location_id
        elif type_ == m.CLUSTER:
            location = obj._location_id
        for pk in reversed(self.places.line(location)):
            if found := self._if_covered(m.LOCATION, pk):
                return found
        return self._if_covered(m.SITE, site)

    @staticmethod
    def _keys(pairs: Iterable[tuple[str, int]]) -> dict[tuple[str, int], dict]:
        by_type = defaultdict(set)
        for type_, pk in pairs:
            by_type[type_].add(pk)
        return {
            (type_, pk): {"externalType": type_, "externalId": m.external_id(pk, created)}
            for type_, pks in by_type.items()
            for pk, created in MODELS[type_].objects.filter(pk__in=pks).values_list("pk", "created")
        }
