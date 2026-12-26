import kopexa
from dcim.models import Device, DeviceRole, Location, Site
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from extras.models import Tag

from .. import runner
from ..models import Connection, PendingChange, SyncRecord, Target
from ..scope import select
from .base import SyncCase

GONE, DRAFT = "ASSET_STATUS_DISPOSED", "ASSET_STATUS_DRAFT"


class FullSyncTest(SyncCase):
    def test_everything_with_its_places_in_order(self):
        Site.objects.create(name="Empty", slug="empty")
        self.device(location=self.room, rack=self.rack, position=3, platform=self.linux)
        self.vm()
        self.sync()
        types = list(dict.fromkeys(r["externalType"] for r in self.kopexa.sent))
        self.assertEqual(
            types,
            [
                "dcim.site",
                "dcim.location",
                "dcim.device",
                "virtualization.cluster",
                "virtualization.virtualmachine",
            ],
        )
        self.assertEqual([a["displayName"] for a in self.kopexa.by_type("dcim.site")], ["Berlin"])
        self.assertEqual(
            [a["displayName"] for a in self.kopexa.by_type("dcim.location")], ["House A", "Room 1"]
        )
        self.assertEqual(self.kopexa.named("Room 1")["location"], "Berlin / House A")
        self.assertEqual(self.kopexa.named("vm1")["kind"], "VIRTUAL_MACHINE")
        self.assertEqual(self.kopexa.named("prod")["kind"], "GROUP")
        self.assertEqual(self.kopexa.named("srv1")["os"], "Debian 13")
        self.assertEqual(self.connection.problem, "")
        self.assertIsNotNone(self.connection.last_full)

    def test_no_status_for_existing_assets(self):
        device = self.device()
        self.sync()
        self.kopexa.named("srv1")["status"] = "ASSET_STATUS_ACTIVE"
        device.status = "offline"
        device.save()
        self.sync()
        self.assertFalse([r for r in self.kopexa.sent if "status" in r])
        self.assertEqual(self.kopexa.named("srv1")["status"], "ASSET_STATUS_ACTIVE")

    def test_values_removed_in_netbox_are_cleared_once_sent(self):
        device = self.device(serial="S1")
        self.sync()
        device.serial = ""
        device.save()
        self.sync()
        self.assertEqual(self.kopexa.named("srv1")["serial"], "")
        self.kopexa.named("srv1")["serial"] = "typed by hand"
        self.sync()
        self.assertEqual(self.kopexa.named("srv1")["serial"], "typed by hand")

    def test_batches(self):
        Device.objects.bulk_create(
            Device(name=f"d{n}", device_type=self.type, role=self.role, site=self.site) for n in range(450)
        )
        self.sync()
        sizes = [len(c) for c in self.kopexa.calls if c[0]["externalType"] == "dcim.device"]
        self.assertEqual(sizes, [200, 200, 50])

    def test_queries_do_not_grow_with_the_devices(self):
        counts = []
        for more in (5, 150):
            Device.objects.bulk_create(
                Device(name=f"{more}-{n}", device_type=self.type, role=self.role, site=self.site)
                for n in range(more)
            )
            with CaptureQueriesContext(
                connection,
            ) as context:
                self.sync()
            counts.append(len(context))
        self.assertLessEqual(counts[1], counts[0] + 5)

    def test_kind_by_role_reaches_child_roles_and_never_changes(self):
        child = DeviceRole.objects.create(name="Web", slug="web", parent=self.role)
        self.target.kinds = {str(self.role.pk): "SERVER"}
        self.target.save()
        self.device(role=child)
        self.sync()
        self.assertEqual(self.kopexa.named("srv1")["kind"], "SERVER")
        self.target.kinds = {}
        self.target.save()
        self.sync()
        self.assertEqual(self.kopexa.sent[-1]["kind"], "SERVER")
        self.assertFalse(SyncRecord.objects.filter(state="rejected").exists())


class LinkTest(SyncCase):
    def links(self):
        return [a.get("externalUrl") for a in map(self.kopexa.named, ("NetBox", "Berlin", "srv1"))]

    def setUp(self):
        super().setUp()
        Target.objects.filter(pk=self.target.pk).update(group="NetBox")
        self.item = self.device()

    def base(self, url):
        Connection.objects.filter(pk=self.connection.pk).update(base_url=url)

    def test_leads_back_to_the_object(self):
        self.sync()
        base = "https://netbox.example.com"
        self.assertEqual(
            self.links(),
            [base, base + self.site.get_absolute_url(), base + self.item.get_absolute_url()],
        )

    def test_a_netbox_without_https_links_too(self):
        self.base("http://netbox.local")
        self.sync()
        self.assertEqual(self.links()[0], "http://netbox.local")
        self.assertFalse(SyncRecord.objects.filter(state="rejected").exists())

    def test_none_without_an_address(self):
        self.base("")
        self.sync()
        self.assertEqual(self.links(), [None] * 3)
        self.assertFalse(SyncRecord.objects.filter(state="rejected").exists())

    def test_is_cleared_when_the_address_goes(self):
        self.sync()
        self.base("")
        self.sync()
        self.assertEqual(self.links(), [""] * 3)


class TakeOverTest(SyncCase):
    def test_hand_entered_asset_with_another_device_kind(self):
        self.kopexa.by_hand(displayName="old", kind="SERVER", internalId="0815", serial="typed")
        self.device(asset_tag="0815")
        self.sync()
        asset = self.kopexa.named("srv1")
        self.assertEqual((asset["kind"], asset["serial"]), ("SERVER", "typed"))

    def test_many_new_devices_read_the_space_once(self):
        for n in range(10):
            self.kopexa.by_hand(displayName=f"old{n}", kind="SERVER", internalId=str(n))
            self.device(f"d{n}", asset_tag=str(n))
        self.sync()
        self.assertEqual(len(self.kopexa.by_type("dcim.device")), 10)

    def test_number_of_something_else_is_a_rejection_that_heals(self):
        other = self.kopexa.by_hand(displayName="Licence", kind="SOFTWARE", internalId="0815")
        device = self.device(asset_tag="0815")
        self.device("srv2")
        self.sync()
        self.assertEqual(self.row(device).state, "rejected")
        self.assertEqual(self.row(device).rejection, "UPSERT_REJECTION_INTERNAL_ID_IN_USE")
        self.kopexa.named("srv2")
        other["internalId"] = ""
        self.sync()
        self.assertEqual(self.row(device).state, "synced")

    def test_kind_of_an_asset_that_differs_from_the_record(self):
        device = self.device()
        self.sync()
        self.kopexa.named("srv1")["kind"] = "X_BLADE"
        self.sync()
        self.assertEqual((self.row(device).kind, self.row(device).state), ("X_BLADE", "synced"))


class NumbersTest(SyncCase):
    def numbers(self):
        return {a["displayName"]: a.get("internalId") for a in self.kopexa.by_type("dcim.device")}

    def test_deleted_and_created_again(self):
        self.device(asset_tag="0815").delete()
        self.sync()
        old = self.device("old", asset_tag="0815")
        self.sync()
        old.delete()
        self.device("new", asset_tag="0815")
        self.sync()
        self.assertEqual(self.numbers(), {"old": "", "new": "0815"})
        self.assertEqual(self.kopexa.named("old")["status"], GONE)
        self.assertEqual(self.kopexa.named("new")["status"], DRAFT)

    def test_two_devices_swap_their_tags(self):
        one, two = self.device("one", asset_tag="1"), self.device("two", asset_tag="2")
        self.sync()
        Device.objects.filter(pk=one.pk).update(asset_tag=None)
        Device.objects.filter(pk=two.pk).update(asset_tag="1")
        Device.objects.filter(pk=one.pk).update(asset_tag="2")
        self.sync()
        self.assertEqual(self.numbers(), {"one": "2", "two": "1"})
        self.assertFalse(SyncRecord.objects.exclude(state="synced").exists())

    def test_a_tag_is_passed_on(self):
        one, two = self.device("one", asset_tag="1"), self.device("two", asset_tag="2")
        self.sync()
        Device.objects.filter(pk=two.pk).update(asset_tag="3")
        Device.objects.filter(pk=one.pk).update(asset_tag="2")
        self.sync()
        self.assertEqual(self.numbers(), {"one": "2", "two": "3"})

    def test_a_tag_of_a_deleted_device_that_is_left_alone(self):
        Connection.objects.update(dispose_deleted=False)
        old = self.device("old", asset_tag="1")
        self.sync()
        old.delete()
        self.device("new", asset_tag="1")
        self.sync()
        self.assertEqual(self.numbers(), {"old": "", "new": "1"})

    def test_a_tag_of_a_device_that_left_the_selection(self):
        old = self.device("old", asset_tag="1")
        self.sync()
        self.target.excluded_roles.add(other := DeviceRole.objects.create(name="Other", slug="other"))
        Device.objects.filter(pk=old.pk).update(role=other)
        self.sync()
        Device.objects.filter(pk=old.pk).update(asset_tag=None)
        self.device("new", asset_tag="1")
        self.sync()
        self.assertEqual(self.numbers(), {"old": "", "new": "1"})


class DisappearTest(SyncCase):
    def devices(self, count):
        return [self.device(f"d{n}") for n in range(count)]

    def test_deleted(self):
        device = self.device()
        self.sync()
        device.delete()
        self.sync()
        self.assertEqual(self.kopexa.named("srv1")["status"], GONE)
        calls = len(self.kopexa.calls)
        self.sync()
        self.assertFalse([r for c in self.kopexa.calls[calls:] for r in c if r.get("status") == GONE])

    def test_deleted_but_left_alone(self):
        Connection.objects.update(dispose_deleted=False)
        device = self.device()
        self.sync()
        key = self.row(device).pk
        device.delete()
        self.sync()
        self.assertEqual(SyncRecord.objects.get(pk=key).state, "gone")
        self.assertEqual(self.kopexa.named("srv1")["status"], DRAFT)
        Connection.objects.update(dispose_deleted=True)
        self.sync()
        self.assertEqual(self.kopexa.named("srv1")["status"], GONE)

    def test_old_primary_key_for_a_new_object(self):
        device = self.device()
        self.sync()
        pk = device.pk
        device.delete()
        Device.objects.bulk_create(
            [Device(pk=pk, name="other", device_type=self.type, role=self.role, site=self.site)]
        )
        SyncRecord.objects.filter(object_id=pk, type="dcim.device").update(external_id=f"{pk}-1")
        self.kopexa.named("srv1")["externalKey"]["id"] = f"{pk}-1"
        self.sync()
        self.assertEqual(self.kopexa.named("srv1")["status"], GONE)
        self.assertEqual(self.kopexa.named("other")["status"], DRAFT)

    def test_back_again(self):
        device = self.device()
        self.sync()
        SyncRecord.objects.filter(object_id=device.pk).update(state="disposed", disposed=True)
        self.kopexa.named("srv1")["status"] = GONE
        self.sync()
        self.assertEqual(self.kopexa.named("srv1")["status"], DRAFT)

    def test_a_changed_filter_disposes_of_nothing(self):
        self.devices(30)
        self.sync()
        self.target.mode = "tag"
        self.target.save()
        self.sync()
        self.assertFalse([a for a in self.kopexa.stored if a["status"] == GONE])
        self.assertEqual(SyncRecord.objects.filter(state="out", type="dcim.device").count(), 30)

    def test_the_brake(self):
        devices = self.devices(30)
        self.sync()
        for device in devices[:25]:
            device.delete()
        self.device("new")
        self.sync()
        self.assertEqual(self.target.held_back, 25)
        self.assertFalse([a for a in self.kopexa.stored if a["status"] == GONE])
        self.kopexa.named("new")
        self.assertEqual(SyncRecord.objects.filter(state="gone").count(), 25, "so that a person can look")

        self.target.release_brake = True
        self.target.save()
        devices[25].delete()
        self.sync()
        self.assertEqual(self.target.held_back, 26, "more than was approved")

        self.target.release_brake = True
        self.target.save()
        self.sync()
        self.assertEqual(self.target.held_back, 0)
        self.assertEqual(len([a for a in self.kopexa.stored if a["status"] == GONE]), 26)

    def test_asset_kopexa_no_longer_has(self):
        device = self.device()
        self.sync()
        self.kopexa.stored = [a for a in self.kopexa.stored if a["displayName"] != "srv1"]
        device.delete()
        self.sync()
        self.sync()
        self.assertEqual(SyncRecord.objects.get(type="dcim.device").state, "disposed")


class ScopeTest(SyncCase):
    def names(self, **target):
        for field, value in target.items():
            if isinstance(value, list) and field != "restricted":
                getattr(self.target, field).set(value)
            else:
                setattr(self.target, field, value)
        self.target.save()
        keys = select(self.target).keys
        return set(Device.objects.filter(pk__in=keys["dcim.device"]).values_list("name", flat=True))

    def test_modes(self):
        child = DeviceRole.objects.create(name="Web", slug="web", parent=self.role)
        switch = DeviceRole.objects.create(name="Switch", slug="switch")
        self.device("a", role=child)
        tagged = self.device("b", role=switch)
        self.device("c", status="planned")
        tags = [Tag.objects.create(name=n, slug=n) for n in ("isms", "other")]
        tagged.tags.set(tags)
        self.assertEqual(self.names(), {"a", "b"})
        self.assertEqual(self.names(excluded_roles=[self.role]), {"b"})
        self.assertEqual(self.names(mode="role", roles=[self.role]), {"a"})
        self.assertEqual(self.names(mode="role", roles=[]), set())
        self.assertEqual(self.names(mode="tag", tags=tags, excluded_roles=[]), {"b"})
        self.assertEqual(len(select(self.target).keys["dcim.device"]), 1, "two tags, one device")

    def test_a_filter_whose_last_entry_was_deleted_matches_nothing(self):
        other = Site.objects.create(name="Bonn", slug="bonn")
        self.device("a")
        self.assertEqual(self.names(sites=[other], restricted=["sites"]), set())
        other.delete()
        self.assertEqual(self.names(), set())

    def test_vm_without_role_or_site(self):
        self.vm(role=None)
        self.target.excluded_roles.set([self.role])
        self.assertEqual(len(select(self.target).keys["virtualization.virtualmachine"]), 1)


class RebuildTest(SyncCase):
    def test_lost_tables(self):
        device = self.device(asset_tag="1")
        gone = self.device("gone")
        self.sync()
        before = SyncRecord.objects.count()
        SyncRecord.objects.all().delete()
        gone.delete()
        self.sync()
        self.assertEqual(SyncRecord.objects.count(), before)
        self.assertEqual(self.row(device).internal_id, "1")
        self.assertEqual(self.kopexa.named("gone")["status"], GONE)

    def test_a_restored_backup_knows_only_older_assets(self):
        self.device("old")
        self.sync()
        lost = self.device("lost", asset_tag="1")
        self.sync()
        SyncRecord.objects.filter(object_id=lost.pk, type="dcim.device").delete()
        lost.delete()
        self.device("again", asset_tag="1")
        self.sync()
        self.assertEqual(self.kopexa.named("lost")["status"], GONE)
        self.assertEqual(self.kopexa.named("again")["internalId"], "1")


class FailureTest(SyncCase):
    def test_a_lost_answer_leaves_no_orphan(self):
        device = self.device(asset_tag="1")
        store = self.kopexa.batch_upsert

        def lose(space, records, **options):
            answers = list(store(space, records, **options))
            if records[0]["externalType"] == "dcim.device":
                raise kopexa.UncertainError("no answer")
            return answers

        self.kopexa.assets.batch_upsert = lose
        with self.assertRaises(kopexa.UncertainError):
            self.sync()
        self.kopexa.assets.batch_upsert = store
        self.assertEqual(self.row(device).state, "sent")
        device.delete()
        self.device("new", asset_tag="1")
        self.sync()
        self.assertEqual(self.kopexa.named("srv1")["status"], GONE)
        self.assertEqual(self.kopexa.named("new")["internalId"], "1")

    def test_a_killed_worker_loses_no_request(self):
        self.device()
        self.sync()
        self.kopexa.fail_on_call[len(self.kopexa.calls) + 1] = SystemExit()
        with self.assertRaises(SystemExit):
            self.sync()
        self.assertTrue(runner.due(Connection.objects.get()))

    def test_a_blank_name_stops_nothing(self):
        vm = self.vm(" ")
        self.device(" ")
        self.sync()
        self.assertEqual(self.connection.problem, "")
        self.assertEqual(self.row(vm).label, f"#{vm.pk}")

    def test_back_again_after_a_rejection(self):
        device = self.device(asset_tag="1")
        self.sync()
        SyncRecord.objects.filter(object_id=device.pk).update(state="disposed", disposed=True, internal_id="")
        asset = self.kopexa.named("srv1")
        asset |= {"status": GONE, "internalId": ""}
        other = self.kopexa.by_hand(displayName="L", kind="SOFTWARE", internalId="1")
        self.sync()
        self.assertEqual(self.row(device).state, "rejected")
        other["internalId"] = ""
        self.sync()
        self.assertEqual(asset["status"], DRAFT)

    def test_finishing_does_not_cost_a_query_per_change(self):
        self.device()
        self.sync()
        counts = []
        for number in (1, 100):
            PendingChange.objects.bulk_create(
                PendingChange(type="dcim.device", object_id=1) for _ in range(number)
            )
            with CaptureQueriesContext(connection) as queries:
                self.sync(full=False)
            counts.append(len(queries))
        self.assertEqual(*counts)

    def test_a_space_nobody_started_gets_nothing(self):
        self.device()
        Target.objects.update(started=False)
        self.sync()
        self.assertEqual(self.kopexa.calls, [])

    def test_a_failure_in_the_middle_changes_nothing_for_the_worse(self):
        doomed = self.device("doomed")
        for n in range(3):
            self.device(f"d{n}")
        self.sync()
        doomed.delete()
        PendingChange.objects.create(type="dcim.device", object_id=1)
        self.kopexa.fail_on_call[len(self.kopexa.calls) + 2] = kopexa.ServerError("down", status=503)
        with self.assertRaises(kopexa.ServerError):
            self.sync()
        self.connection.refresh_from_db()
        self.assertEqual(self.connection.problem, "server")
        self.assertFalse(self.connection.paused)
        self.assertTrue(PendingChange.objects.exists())
        self.sync()
        self.assertEqual(self.connection.problem, "")
        self.assertFalse(PendingChange.objects.exists())

    def test_a_refused_sign_in_pauses(self):
        self.device()
        for skew, code in ((None, "login"), (-600.0, "clock")):
            error = kopexa.AuthenticationError("no", status=401)
            error.clock_skew = skew
            self.kopexa.fail_on_call[len(self.kopexa.calls) + 1] = error
            with self.assertRaises(kopexa.AuthenticationError):
                self.sync()
            self.connection.refresh_from_db()
            self.assertEqual(self.connection.problem, code)
            self.assertTrue(self.connection.paused)

    def test_one_lost_space_does_not_stop_the_others(self):
        Target.objects.create(connection=self.connection, space="spaces/t", space_name="Two", started=True)
        self.device()
        self.kopexa.fail_on_call[1] = kopexa.NotFoundError("gone", status=404)
        self.sync()
        self.assertEqual(self.connection.problem, "space")
        self.kopexa.named("srv1")

    @override_settings(SECRET_KEY="x" * 60)
    def test_unreadable_key(self):
        from .. import crypto

        self.connection.sealed_key = crypto.seal("k", "y" * 60)
        self.connection.save()
        with self.assertRaises(crypto.Unreadable):
            runner.run(self.connection, __import__("logging").getLogger("t"))
        self.connection.refresh_from_db()
        self.assertEqual(self.connection.problem, "key")


class ChangesTest(SyncCase):
    def test_only_what_changed_is_sent(self):
        self.device("a")
        device = self.device("b", location=self.room)
        self.sync()
        start = len(self.kopexa.calls)
        device.serial = "S9"
        device.save()
        self.sync(full=False)
        sent = [r for c in self.kopexa.calls[start:] for r in c]
        self.assertEqual([r["displayName"] for r in sent], ["b"])
        self.assertFalse(PendingChange.objects.exists())

    def test_new_device_brings_its_place(self):
        self.device("a")
        self.sync()
        start = len(self.kopexa.calls)
        self.device("b", location=self.room)
        self.sync(full=False)
        sent = [r["displayName"] for c in self.kopexa.calls[start:] for r in c]
        self.assertEqual(sent, ["House A", "Room 1", "b"])

    def test_deleted_is_reported(self):
        device = self.device()
        self.sync()
        device.delete()
        self.sync(full=False)
        self.assertEqual(self.kopexa.named("srv1")["status"], GONE)

    def test_leaves_the_selection(self):
        tag = Tag.objects.create(name="isms", slug="isms")
        self.target.mode = "tag"
        self.target.save()
        self.target.tags.set([tag])
        device = self.device()
        device.tags.add(tag)
        self.sync()
        device.tags.clear()
        device.save()
        self.sync(full=False)
        self.assertEqual(self.row(device).state, "out")

    def test_locations_that_move(self):
        self.device(location=self.room)
        self.sync()
        Location.objects.filter(pk=self.building.pk).update(name="House B")
        self.sync()
        self.assertEqual(self.kopexa.named("srv1")["location"], "Berlin / House B / Room 1")
