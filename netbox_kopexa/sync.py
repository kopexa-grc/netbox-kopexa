"""Brings one target in step with NetBox."""

from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import timedelta
from itertools import batched

from django.utils import timezone

from . import mapping as m
from .models import SyncRecord
from .scope import MODELS, Selection, role_line, role_parents, select
from .tree import GROUP_KEY, MAX_PARENTS, Tree

BATCH = 200
BRAKE_COUNT, BRAKE_SHARE = 20, 0.10
READ_BACK = timedelta(days=7)
LOOKUPS = 5
"""Up to this many new devices are looked up one by one, more by reading the space once."""

DISPOSED, DRAFT = "ASSET_STATUS_DISPOSED", "ASSET_STATUS_DRAFT"
REJECTED = "UPSERT_OUTCOME_REJECTED"
KIND_CHANGED = "UPSERT_REJECTION_KIND_CHANGED"
STATUS_NOT_ALLOWED = "UPSERT_REJECTION_STATUS_NOT_ALLOWED"
NUMBER_IN_USE = "UPSERT_REJECTION_INTERNAL_ID_IN_USE"
DEVICE_KINDS = {"HARDWARE", "SERVER", "NETWORK_DEVICE", "LAPTOP", "SMARTPHONE"}

State = SyncRecord.State


@dataclass
class Entry:
    """A record to send and the row that remembers it."""

    row: SyncRecord
    data: dict


class Syncer:
    def __init__(self, target, api, log):
        self.target, self.api, self.log = target, api, log
        self.records = target.records
        self.base_url = target.connection.base_url.rstrip("/")
        self.parents = role_parents()
        self.statuses = target.connection.statuses
        self.count = Counter()
        self._space: dict[str, dict] | None = None
        self.has_read = False
        self.skipped: list[Entry] = []
        """Records with a parent Kopexa did not know."""

    # --- the two ways in ---

    def full(self) -> Counter:
        read = self.target.read_back
        if not read or read + READ_BACK <= timezone.now() or not self.records.exists():
            self.rebuild()
        # First, because it frees inventory numbers.
        self.disappear()
        self.send_group()
        selection = select(self.target)
        in_use = self.send(selection, Tree(self.target, selection))
        # An asset nobody remembers may hold the number, for example after a restore.
        if in_use and not self.has_read and self.rebuild():
            self.disappear()
            # Everything again: others may depend on what comes only now.
            self.send(selection, Tree(self.target, selection))
        self.leave(selection)
        if not self.target.group:
            self.dissolve_group()
        return self.count

    def changes(self, changed: dict[str, set[int]], *, deleted: bool) -> Counter:
        if deleted:
            self.disappear()
        if deleted or any(changed.values()):
            selection = select(self.target, changed)
            there = self.records.filter(exists=True)
            known = set(there.filter(state=State.SYNCED).values_list("type", "object_id"))
            if self.target.group and (m.GROUP, 0) not in known:
                self.send_group()
            # An asset whose last update was rejected is there all the same. Of what has
            # changed, only what is still selected counts.
            parents = known | set(there.filter(state=State.REJECTED).values_list("type", "object_id"))
            parents -= {(type_, pk) for type_, pks in changed.items() for pk in pks}
            tree = Tree(self.target, selection, parents)
            # Places and clusters are only sent along if Kopexa does not have them yet.
            for type_ in (m.SITE, m.LOCATION, m.CLUSTER):
                selection.keys[type_] = [pk for pk in selection.keys[type_] if (type_, pk) not in known]
            if deleted or changed.get(m.DEVICE):
                # A cluster hangs below its hosts, and nothing says which one a device left.
                selection.keys[m.CLUSTER] += sorted(pk for type_, pk in known if type_ == m.CLUSTER)
            self.send(selection, tree)
            self.leave(selection, changed)
        return self.count

    # --- sending ---

    def put(self, data: list[dict]) -> list[dict]:
        # The released SDK does not know "parents" yet. It sends while the answers are read.
        return list(self.api.assets.batch_upsert(self.target.space, data))

    def send(self, selection: Selection, tree: Tree) -> list[Entry]:
        """Returns the devices whose inventory number something else in Kopexa has."""
        in_use: list[Entry] = []
        self.skipped = []
        for type_ in m.TYPES:
            failed: list[Entry] = []
            for objects in batched(selection.objects(type_), BATCH):
                entries = self.entries(type_, objects, tree)
                self.free_numbers(entries)
                rejected = self.upsert(entries)
                self.correct_kind(rejected[KIND_CHANGED])
                failed += [entry for part in rejected.values() for entry in part]
                if type_ == m.DEVICE:
                    in_use += rejected[NUMBER_IN_USE]
            if type_ == m.DEVICE:
                in_use = self.swap_numbers(in_use)
                # Their chassis may have come after them.
                again, self.skipped = self.skipped, []
                self.upsert(again)
            tree.drop(type_, [e.row.object_id for e in failed if not e.row.exists])
        if self.skipped:
            self.count["links skipped"] = len(self.skipped)
        return in_use

    def entries(self, type_: str, objects: Iterable, tree: Tree) -> list[Entry]:
        objects = list(objects)
        parents = tree.parents(type_, objects)
        rows = {
            row.external_id: row
            for row in self.records.filter(type=type_, object_id__in=[obj.pk for obj in objects])
        }
        entries, new = [], []
        for obj in objects:
            url = f"{self.base_url}{obj.get_absolute_url()}" if self.base_url else ""
            data = m.record(obj, type_, path=tree.places.path, url=url)
            if len(parents[obj.pk]) > MAX_PARENTS:
                self.log.warning(f"{obj}: Kopexa takes {MAX_PARENTS} of its {len(parents[obj.pk])} parents")
            data["parents"] = {"keys": parents[obj.pk][:MAX_PARENTS]}
            row = rows.get(data["externalId"])
            if row is None:
                row = SyncRecord(
                    target=self.target,
                    type=type_,
                    object_id=obj.pk,
                    external_id=data["externalId"],
                )
            if not row.exists:
                row.kind = self.kind(obj, type_)
                if type_ == m.DEVICE and "internalId" in data:
                    new.append((row, data["internalId"]))
            row.label = data["displayName"]
            self.set_status(row, data, self.statuses.get(obj.status, ""))
            entries.append(Entry(row, m.with_cleared(data, row.sent)))
        self.adopt(new)
        for entry in entries:
            entry.data["kind"] = entry.row.kind
        return entries

    @staticmethod
    def set_status(row: SyncRecord, data: dict, status: str) -> None:
        if not status:
            row.status = ""
            if row.disposed:
                data["status"] = DRAFT  # back again: a person should look at it
        elif row.disposed or row.status != status:
            data["status"] = f"ASSET_STATUS_{status}"
        if status == "DISPOSED":
            # It would go on raising the protection need of its parents.
            data["parents"] = {"keys": []}

    def kind(self, obj, type_: str) -> str:
        if type_ == m.DEVICE:
            for role in role_line(obj.role_id, self.parents):
                if kind := self.target.kinds.get(str(role)):
                    return kind
        return m.KINDS[type_]

    def adopt(self, new: list[tuple[SyncRecord, str]]) -> None:
        """Takes the kind of an asset somebody entered by hand with the same inventory
        number. With another kind Kopexa would refuse the device."""
        if self._space is None and len(new) > LOOKUPS:
            assets = self.api.assets.list(self.target.space)
            self._space = {a["internalId"]: a for a in assets if a.get("internalId")}
        for row, number in new:
            if self._space is not None:
                asset = self._space.get(number)
            else:
                asset = next(iter(self.api.assets.list(self.target.space, internal_id=number)), None)
            if not asset or (asset.get("externalKey") or {}).get("id"):
                continue
            kind = asset.get("kind", "")
            if kind in DEVICE_KINDS or kind.startswith("X_"):
                row.kind = kind

    def upsert(self, entries: list[Entry]) -> dict[str, list[Entry]]:
        """Sends the entries and remembers each answer. Returns the rejected ones."""
        rejected: dict[str, list[Entry]] = {KIND_CHANGED: [], NUMBER_IN_USE: []}
        for part in batched(entries, BATCH):
            rows = []
            self.announce([e for e in part if not e.row.exists])
            answers = self.put([e.data for e in part])
            for entry, answer in zip(part, answers, strict=True):
                row = entry.row
                self.count[answer["outcome"]] += 1
                if answer.get("skippedParents"):
                    self.skipped.append(entry)
                if answer["outcome"] == REJECTED:
                    # An earlier attempt without an answer may still have arrived.
                    row.uncertain = row.was_uncertain
                    if not row.exists:
                        row.internal_id = row.was_internal_id
                    row.state = State.REJECTED
                    row.rejection = answer.get("rejection", "")
                    row.field = answer.get("field", "")
                    rejected.setdefault(row.rejection, []).append(entry)
                else:
                    self.accept(entry)
                rows.append(row)
            self.save(rows)
        if refused := rejected.pop(STATUS_NOT_ALLOWED, None):
            # A Kopexa that lets no app set this status. The rest of the asset counts.
            self.log.warning(f"Kopexa rejected the status of {len(refused)} assets. Syncing them without it.")
            self.count[REJECTED] -= len(refused)
            self.count = +self.count  # drops what is zero
            for entry in refused:
                del entry.data["status"]
            for code, entries in self.upsert(refused).items():
                rejected.setdefault(code, []).extend(entries)
        return rejected

    def announce(self, entries: list[Entry]) -> None:
        """Remembers new assets before they are sent. If the answer gets lost, the asset
        can still be found and disposed of, and its inventory number be freed."""
        for entry in entries:
            row = entry.row
            row.was_uncertain, row.was_internal_id = row.uncertain, row.internal_id
            row.uncertain, row.state = True, State.SENT
            row.internal_id = entry.data.get("internalId", row.internal_id)
        if entries:
            self.save([entry.row for entry in entries])

    @staticmethod
    def accept(entry: Entry) -> None:
        row, data = entry.row, entry.data
        row.exists, row.uncertain = True, False
        # Without a name it is what is gone in NetBox. An object that is still there can
        # be disposed in Kopexa too, and goes on being synced.
        row.disposed = data.get("status") == DISPOSED and "displayName" not in data
        row.state = State.DISPOSED if row.disposed else State.SYNCED
        if "status" in data:
            row.status = data["status"].removeprefix("ASSET_STATUS_")
        row.rejection = row.field = ""
        if "internalId" in data:
            row.internal_id = data["internalId"]
        touched = [field for field in m.LED if field in data]
        row.sent = [field for field in m.LED if (data[field] if field in touched else field in row.sent)]

    def save(self, rows: list[SyncRecord]) -> None:
        now = timezone.now()
        for row in rows:
            row.updated = now
        SyncRecord.objects.bulk_create(
            rows,
            update_conflicts=True,
            unique_fields=["target", "type", "external_id"],
            update_fields=[
                "object_id", "label", "kind", "exists", "internal_id",
                "sent", "state", "rejection", "field", "updated", "uncertain", "disposed", "status",
            ],
        )  # fmt: skip

    # --- putting right what Kopexa rejected ---

    def correct_kind(self, entries: list[Entry]) -> None:
        """A kind never changes. Send the one the asset has."""
        again = []
        for entry in entries:
            found = self.api.assets.list(
                self.target.space,
                source=f"apps/{self.target.connection.app_id}",
                external_type=entry.row.type,
                external_id=entry.row.external_id,
            )
            if asset := next(iter(found), None):
                entry.row.kind = entry.data["kind"] = asset["kind"]
                again.append(entry)
        if again:
            self.upsert(again)

    @staticmethod
    def without_number(row: SyncRecord) -> Entry:
        """Clears the inventory number and changes nothing else."""
        return Entry(row, {**_key(row), "internalId": ""})

    def free_numbers(self, entries: list[Entry]) -> None:
        """An asset tag exists once in NetBox. If a device has one now, assets whose
        device was deleted or left the selection give it back."""
        numbers = {e.data["internalId"] for e in entries if e.data.get("internalId")}
        ended = [State.DISPOSED, State.OUT]
        if not self.target.held_back:  # else a person is still to decide about the deleted ones
            ended.append(State.GONE)
        holders = self.records.filter(state__in=ended, internal_id__in=numbers).exclude(
            external_id__in=[e.row.external_id for e in entries]
        )
        if rows := list(holders):
            self.release(rows)

    def release(self, rows: list[SyncRecord]) -> None:
        for part in batched(rows, BATCH):
            clearing = [self.without_number(row) for row in part]
            answers = self.put([e.data for e in clearing])
            done = []
            for entry, answer in zip(clearing, answers, strict=True):
                if answer["outcome"] != REJECTED:
                    entry.row.internal_id = ""
                    entry.row.sent = [field for field in entry.row.sent if field != "internalId"]
                    done.append(entry.row)
            self.save(done)

    def swap_numbers(self, entries: list[Entry]) -> list[Entry]:
        """Devices exchanged their asset tags, or passed them on. Those that wait for a
        number of another device of this sync let go of theirs first."""
        if not entries:
            return []
        wanted = {entry.data["internalId"] for entry in entries}
        self.release([e.row for e in entries if e.row.exists and e.row.internal_id in wanted])
        return self.upsert(entries)[NUMBER_IN_USE]

    # --- what is no longer there ---

    def gone(self) -> Iterator[SyncRecord]:
        """Rows whose object no longer exists in NetBox's database. Whether it is still
        selected plays no part: a wrong filter must never dispose of anything."""
        ended = [State.DISPOSED]
        if not self.target.connection.dispose_deleted:
            ended.append(State.GONE)
        for type_, model in MODELS.items():
            rows = list(self.records.filter(type=type_).exclude(state__in=ended))
            for part in batched(rows, 1000):
                created = dict(
                    model.objects.filter(pk__in=[row.object_id for row in part]).values_list("pk", "created")
                )
                for row in part:
                    alive = row.object_id in created
                    if not alive or row.external_id != m.external_id(row.object_id, created[row.object_id]):
                        yield row

    def disappear(self) -> None:
        rows = list(self.gone())
        never = [row.pk for row in rows if not row.exists and not row.uncertain]
        self.records.filter(pk__in=never).delete()
        rows = [row for row in rows if row.exists or row.uncertain]
        if not self.target.connection.dispose_deleted:
            self.records.filter(pk__in=[row.pk for row in rows]).update(state=State.GONE)
            self.brake(0)
            return
        total = self.records.filter(exists=True).exclude(state=State.DISPOSED).exclude(type=m.GROUP).count()
        many = len(rows) > BRAKE_COUNT and len(rows) > total * BRAKE_SHARE
        # The approval covers the number a person saw, not whatever comes later.
        if many and not (self.target.release_brake and len(rows) <= self.target.held_back):
            self.log.warning(f"{len(rows)} assets would be disposed of. Waiting for a confirmation.")
            self.records.filter(pk__in=[row.pk for row in rows]).update(state=State.GONE)
            self.brake(len(rows))
            return
        for part in batched(rows, BATCH):
            # A disposed asset would go on raising the protection need of its parents.
            answers = self.put([{**_key(row), "status": DISPOSED, "parents": {"keys": []}} for row in part])
            done = []
            for row, answer in zip(part, answers, strict=True):
                # Without a name Kopexa refuses only an asset it does not have.
                missing = answer.get("field") == "display_name"
                if answer["outcome"] == REJECTED and not missing:
                    self.log.warning(f"{row.type} {row.object_id}: {answer.get('rejection')}")
                    row.state = State.GONE
                else:
                    row.state = State.DISPOSED
                    row.exists, row.uncertain, row.disposed = not missing, False, True
                    if missing:
                        row.internal_id = ""
                    self.count["disposed"] += 1
                done.append(row)
            self.save(done)
        self.brake(0)

    def brake(self, held_back: int) -> None:
        self.target.held_back, self.target.release_brake = held_back, False
        self.target.save(update_fields=["held_back", "release_brake"])

    def leave(self, selection: Selection, only: dict[str, set[int]] | None = None) -> None:
        """Marks what is still in NetBox but no longer selected. Kopexa keeps it as it is."""
        for type_ in m.TYPES:
            rows = self.records.filter(type=type_, state__in=[State.SENT, State.SYNCED, State.REJECTED])
            if only is not None:
                if type_ not in only:
                    continue
                rows = rows.filter(object_id__in=only[type_])
            keys = set(selection.keys[type_])
            out = [pk for pk, object_id in rows.values_list("pk", "object_id") if object_id not in keys]
            for part in batched(out, 1000):
                self.records.filter(pk__in=part, exists=False, uncertain=False).delete()
                self.records.filter(pk__in=part).update(state=State.OUT, rejection="", field="")
                self.count["out"] += len(part)

    # --- the main group ---

    def send_group(self) -> None:
        if not self.target.group:
            return
        row = self.records.filter(type=m.GROUP).first() or SyncRecord(
            target=self.target, type=m.GROUP, object_id=0, external_id=m.GROUP_ID
        )
        data = m.group(self.target.group, self.base_url)
        row.label, row.kind = data["displayName"], data["kind"]
        self.set_status(row, data, "ACTIVE")  # NetBox has no status for it
        self.upsert([Entry(row, m.with_cleared(data, row.sent))])

    def dissolve_group(self) -> None:
        """Somebody emptied the setting. What was just sent hangs below the group no longer;
        what is not selected any more is still there and must not vanish with it."""
        row = self.records.filter(type=m.GROUP).exclude(state=State.DISPOSED).first()
        if row is None:
            return
        if not row.exists and not row.uncertain:
            row.delete()  # it never arrived
            return
        source = f"apps/{self.target.connection.app_id}"
        left = []
        for asset in self.api.assets.list(self.target.space, source=source):
            keys = [p["externalKey"] for p in asset.get("parents", ()) if p.get("externalKey")]
            own = [{"externalType": k["type"], "externalId": k["id"]} for k in keys if k["source"] == source]
            if GROUP_KEY in own:
                key = asset["externalKey"]
                left.append(
                    {
                        "externalType": key["type"],
                        "externalId": key["id"],
                        "kind": asset["kind"],
                        "parents": {"keys": [k for k in own if k != GROUP_KEY]},
                    }
                )
        for part in batched(left, BATCH):
            self.put(list(part))
        # Noted before: if the answer gets lost and somebody sets the group again, it has
        # to come back from disposed.
        row.disposed = True
        self.save([row])
        self.upsert([Entry(row, {**_key(row), "status": DISPOSED})])
        if row.state == State.REJECTED and row.field == "display_name":
            row.delete()  # Kopexa refuses this only for an asset it does not have

    # --- starting over ---

    def rebuild(self) -> int:
        """Reads back what this app brought to the space and adds what no record knows,
        for example after NetBox was restored from a backup."""
        self.has_read = True
        rows = []
        known = set(self.records.values_list("type", "external_id"))
        source = f"apps/{self.target.connection.app_id}"
        for asset in self.api.assets.list(self.target.space, source=source):
            key = asset.get("externalKey") or {}
            pk = key.get("id", "").partition("-")[0]
            if key.get("type") == m.GROUP and pk == m.GROUP_ID:
                pk = "0"
            elif key.get("type") not in MODELS or not (pk.isascii() and pk.isdigit()):
                continue
            if (key["type"], key["id"]) in known:
                continue
            rows.append(
                SyncRecord(
                    target=self.target,
                    type=key["type"],
                    object_id=int(pk),
                    external_id=key["id"],
                    label=asset.get("displayName", "")[:255],
                    kind=asset["kind"],
                    exists=True,
                    disposed=asset.get("status") == DISPOSED,
                    internal_id=asset.get("internalId", ""),
                    sent=[field for field in m.LED if asset.get(field)],
                    state=State.DISPOSED if asset.get("status") == DISPOSED else State.SYNCED,
                )
            )
        if rows:
            self.log.info(f"Read {len(rows)} assets back from Kopexa.")
            for part in batched(rows, BATCH):
                self.save(list(part))
        self.target.read_back = timezone.now()
        self.target.save(update_fields=["read_back"])
        return len(rows)


def _key(row: SyncRecord) -> dict:
    return {"externalType": row.type, "externalId": row.external_id, "kind": row.kind}
