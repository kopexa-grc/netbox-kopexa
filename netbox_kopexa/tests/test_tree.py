import kopexa
from dcim.models import Device, DeviceBay, DeviceType, Location, Site
from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from virtualization.models import Cluster, VirtualMachine

from ..models import SyncRecord, Target
from .base import SyncCase

GROUP = "kopexa.group"


class TreeTest(SyncCase):
    def parents(self, name):
        return self.kopexa.parents(name)

    def test_from_the_machine_to_the_site(self):
        host = self.device(location=self.room, cluster=self.cluster)
        self.vm(device=host)
        self.vm("vm2")
        self.sync()
        self.assertEqual(self.parents("vm1"), ["prod", "srv1"])
        self.assertEqual(self.parents("vm2"), ["prod"])
        self.assertEqual(self.parents("prod"), ["srv1"])
        self.assertEqual(self.parents("srv1"), ["Room 1"])
        self.assertEqual(self.parents("Room 1"), ["House A"])
        self.assertEqual(self.parents("House A"), ["Berlin"])
        self.assertEqual(self.parents("Berlin"), [])

    def test_without_a_location_or_hosts(self):
        self.device()
        self.vm()
        VirtualMachine.objects.create(name="alone", site=self.site)
        self.sync()
        for name in ("srv1", "prod", "alone"):
            self.assertEqual(self.parents(name), ["Berlin"], name)

    def test_what_is_not_selected_is_no_parent(self):
        host = self.device(cluster=self.cluster)
        self.vm(device=host)
        self.target.excluded_roles.add(self.role)
        self.sync()
        self.assertEqual(self.parents("vm1"), ["prod"])
        self.assertEqual(self.parents("prod"), ["Berlin"])

    def test_a_chassis_goes_before_what_is_in_it(self):
        big = DeviceType.objects.create(
            manufacturer=self.type.manufacturer, model="C", slug="c", subdevice_role="parent"
        )
        small = DeviceType.objects.create(
            manufacturer=self.type.manufacturer, model="B", slug="b", subdevice_role="child", u_height=0
        )
        blade = self.device("blade", device_type=small)
        Device.objects.bulk_create(
            Device(name=f"d{n}", device_type=self.type, role=self.role, site=self.site) for n in range(250)
        )
        chassis = self.device("chassis", device_type=big)
        DeviceBay.objects.create(device=chassis, name="1", installed_device=blade)
        self.sync()
        self.assertEqual(self.parents("blade"), ["Berlin", "chassis"])

    def test_a_move_arrives_with_the_change(self):
        device = self.device(location=self.room)
        self.sync()
        other = Site.objects.create(name="Hamburg", slug="hh")
        device.site, device.location = other, Location.objects.create(name="Room 9", slug="r9", site=other)
        device.save()
        self.sync(full=False)
        self.assertEqual(self.parents("srv1"), ["Room 9"])
        self.assertEqual(self.parents("Room 9"), ["Hamburg"])

    def test_a_host_that_leaves_its_cluster(self):
        host = self.device(cluster=self.cluster)
        self.device("srv2", cluster=self.cluster)
        self.sync()
        self.assertEqual(self.parents("prod"), ["srv1", "srv2"])
        host.cluster = None
        host.save()
        self.sync(full=False)
        self.assertEqual(self.parents("prod"), ["srv2"])

    def test_deleted_host(self):
        host = self.device(cluster=self.cluster)
        self.device("srv2", cluster=self.cluster)
        self.sync()
        host.delete()
        self.sync(full=False)
        self.assertEqual(self.parents("srv1"), [])
        self.assertEqual(self.kopexa.named("srv1")["status"], "ASSET_STATUS_DISPOSED")
        self.assertEqual(self.parents("prod"), ["srv2"])

    def test_links_to_other_assets_stay(self):
        self.device()
        self.sync()
        self.kopexa.named("srv1")["parents"].append({"name": "by hand"})
        self.sync()
        self.assertIn({"name": "by hand"}, self.kopexa.named("srv1")["parents"])

    def test_not_more_hosts_than_kopexa_takes(self):
        Device.objects.bulk_create(
            Device(name=f"h{n}", device_type=self.type, role=self.role, site=self.site, cluster=self.cluster)
            for n in range(230)
        )
        self.sync()
        self.assertEqual(len(self.parents("prod")), 200)

    def test_a_rejected_parent_stops_nobody(self):
        self.kopexa.by_hand(displayName="Licence", kind="SOFTWARE", internalId="1")
        host = self.device(asset_tag="1", cluster=self.cluster)
        self.vm(device=host)
        self.sync()
        self.assertEqual(self.parents("vm1"), ["prod"])

    def test_queries_do_not_grow(self):
        counts = []
        for more in (5, 150):
            VirtualMachine.objects.bulk_create(
                VirtualMachine(name=f"{more}-{n}", cluster=self.cluster, site=self.site) for n in range(more)
            )
            Device.objects.bulk_create(
                Device(
                    name=f"{more}-d{n}",
                    device_type=self.type,
                    role=self.role,
                    site=self.site,
                    location=self.room,
                    cluster=self.cluster,
                )
                for n in range(more)
            )
            with CaptureQueriesContext(connection) as context:
                self.sync()
            counts.append(len(context))
        self.assertLessEqual(counts[1], counts[0] + 5)


class LateAndRejectedTest(SyncCase):
    """Parents that Kopexa refuses, or that come later than what hangs below them."""

    def parents(self, name):
        return self.kopexa.parents(name)

    def test_the_only_host_is_rejected(self):
        self.kopexa.by_hand(displayName="Licence", kind="SOFTWARE", internalId="1")
        host = self.device(asset_tag="1", cluster=self.cluster)
        VirtualMachine.objects.create(name="vm", site=self.site, device=host)
        self.sync()
        self.assertEqual(self.parents("prod"), ["Berlin"])
        self.assertEqual(self.parents("vm"), ["Berlin"])

    def test_a_host_that_waits_for_its_number(self):
        old = self.device("old", asset_tag="1")
        self.sync()
        old.asset_tag = "2"
        old.save()
        self.device("new", asset_tag="1", cluster=self.cluster)
        # The new one goes first and is refused until the old one has let go.
        Device.objects.filter(pk=old.pk).update(site=self.site)
        self.sync(full=False)
        self.assertEqual(self.parents("prod"), ["new"])

    def test_a_number_held_by_an_asset_nobody_remembers(self):
        old = self.device("old", asset_tag="1")
        self.sync()
        SyncRecord.objects.filter(object_id=old.pk, type="dcim.device").delete()
        old.delete()
        self.device("new", asset_tag="1", cluster=self.cluster)
        self.sync()
        self.assertEqual(self.parents("prod"), ["new"])

    def test_a_rejected_change_costs_no_links(self):
        host = self.device(cluster=self.cluster)
        vm = self.vm(device=host)
        self.sync()
        self.kopexa.by_hand(displayName="Licence", kind="SOFTWARE", internalId="1")
        host.asset_tag = "1"
        host.save()
        self.sync(full=False)
        self.assertEqual(self.row(host).state, "rejected")
        vm.save()
        self.device("srv2")
        self.sync(full=False)
        self.assertEqual(self.parents("vm1"), ["prod", "srv1"])
        self.assertEqual(self.parents("prod"), ["srv1"])

    def test_a_host_that_is_no_longer_selected(self):
        other = Site.objects.create(name="Hamburg", slug="hh")
        host = self.device(cluster=self.cluster)
        self.device("srv2", cluster=self.cluster)
        self.target.sites.add(self.site)
        self.target.restricted = ["sites"]
        self.target.save()
        self.sync()
        Device.objects.filter(pk=host.pk).update(site=other)
        host.refresh_from_db()
        host.save()
        self.sync(full=False)
        self.assertEqual(self.row(host).state, "out")
        self.assertEqual(self.parents("prod"), ["srv2"])

    def test_bays(self):
        maker = self.type.manufacturer
        big = DeviceType.objects.create(manufacturer=maker, model="C", slug="c", subdevice_role="parent")
        small = DeviceType.objects.create(
            manufacturer=maker, model="B", slug="b", subdevice_role="child", u_height=0
        )
        blade, chassis = self.device("blade", device_type=small), self.device("chassis", device_type=big)
        bay = DeviceBay.objects.create(device=chassis, name="1")
        self.sync()
        self.assertEqual(self.parents("blade"), ["Berlin"])
        bay.installed_device = blade
        bay.save()
        self.sync(full=False)
        self.assertEqual(self.parents("blade"), ["Berlin", "chassis"])
        chassis.delete()
        self.sync(full=False)
        self.assertEqual(self.parents("blade"), ["Berlin"])


class GroupTest(SyncCase):
    def name(self, group):
        Target.objects.filter(pk=self.target.pk).update(group=group)

    def group(self):
        return SyncRecord.objects.get(type=GROUP)

    def test_only_the_top_hangs_below_it(self):
        self.name("NetBox")
        self.device(location=self.room)
        self.sync()
        self.assertEqual(self.kopexa.sent[0]["externalType"], GROUP)
        self.assertEqual(self.kopexa.named("NetBox")["kind"], "GROUP")
        self.assertEqual(self.kopexa.parents("Berlin"), ["NetBox"])
        self.assertEqual(self.kopexa.parents("srv1"), ["Room 1"])

    def test_something_without_any_place(self):
        self.name("NetBox")
        VirtualMachine.objects.create(
            name="vm", cluster=Cluster.objects.create(name="cloud", type=self.cluster.type)
        )
        self.sync()
        self.assertEqual(self.kopexa.parents("cloud"), ["NetBox"])

    def test_set_later_and_renamed(self):
        self.device()
        self.sync()
        self.assertEqual(self.kopexa.by_type(GROUP), [])
        self.name("NetBox")
        self.sync()
        self.assertEqual(self.kopexa.parents("Berlin"), ["NetBox"])
        self.name("Rechenzentrum")
        self.sync()
        self.assertEqual([a["displayName"] for a in self.kopexa.by_type(GROUP)], ["Rechenzentrum"])

    def test_emptied_and_set_again(self):
        self.name("NetBox")
        self.device()
        self.sync()
        self.name("")
        self.sync()
        self.assertEqual(self.kopexa.parents("Berlin"), [])
        self.assertEqual(self.kopexa.named("NetBox")["status"], "ASSET_STATUS_DISPOSED")
        self.assertNotEqual(self.kopexa.named("srv1").get("status"), "ASSET_STATUS_DISPOSED")
        calls = len(self.kopexa.calls)
        self.sync()
        self.assertFalse([r for c in self.kopexa.calls[calls:] for r in c if r["externalType"] == GROUP])
        self.name("NetBox")
        self.sync()
        self.assertEqual(self.kopexa.named("NetBox")["status"], "ASSET_STATUS_ACTIVE")
        self.assertEqual(self.kopexa.parents("Berlin"), ["NetBox"])

    def test_emptying_frees_what_is_no_longer_selected(self):
        self.name("NetBox")
        other = Site.objects.create(name="Hamburg", slug="hh")
        self.device()
        self.device("srv2", site=other)
        self.sync()
        self.target.sites.add(self.site)
        self.target.restricted = ["sites"]
        self.target.save()
        self.sync()
        self.assertEqual(self.kopexa.parents("Hamburg"), ["NetBox"])
        self.name("")
        self.sync()
        self.assertEqual(self.kopexa.parents("Hamburg"), [])
        self.assertEqual(self.kopexa.parents("srv2"), ["Hamburg"])

    def test_a_change_before_the_group_arrived(self):
        self.device()
        self.sync()
        self.name("NetBox")
        self.device("srv2", site=Site.objects.create(name="Hamburg", slug="hh"))
        self.sync(full=False)
        self.assertEqual(self.kopexa.parents("Hamburg"), ["NetBox"])

    def test_lost_records(self):
        self.name("NetBox")
        self.device()
        self.sync()
        SyncRecord.objects.all().delete()
        self.sync()
        self.assertEqual(len(self.kopexa.by_type(GROUP)), 1)
        self.assertEqual((self.group().state, self.group().object_id), ("synced", 0))

    def test_lost_answer(self):
        self.name("NetBox")
        self.device()
        self.kopexa.fail_on_call[1] = ConnectionError()
        with self.assertRaises(ConnectionError):
            self.sync()
        self.sync()
        self.assertEqual(self.group().state, "synced")

    def test_a_group_that_never_arrived(self):
        self.name("NetBox")
        self.device()
        self.kopexa.fail_on_call[1] = ConnectionError()
        with self.assertRaises(ConnectionError):
            self.sync()
        self.name("")
        self.sync()
        self.assertFalse(SyncRecord.objects.filter(type=GROUP).exists())
        self.assertEqual(self.kopexa.by_type(GROUP), [])

    def test_disposed_without_an_answer_and_set_again(self):
        self.name("NetBox")
        self.device()
        self.sync()
        store = self.kopexa.batch_upsert

        def lose(space, records, **options):
            answers = list(store(space, records, **options))
            if records[0].get("status") == "ASSET_STATUS_DISPOSED":
                raise kopexa.UncertainError("no answer")
            return answers

        self.kopexa.assets.batch_upsert = lose
        self.name("")
        with self.assertRaises(kopexa.UncertainError):
            self.sync()
        self.kopexa.assets.batch_upsert = store
        self.name("NetBox")
        self.sync()
        self.assertEqual(self.kopexa.named("NetBox")["status"], "ASSET_STATUS_ACTIVE")

    def test_pages(self):
        self.name("NetBox")
        self.device()
        self.sync()
        user = get_user_model().objects.create_superuser("boss", "b@example.com", "x")
        self.client.force_login(user)
        for search in ("", "?q=NetBox"):
            page = self.client.get(reverse("plugins:netbox_kopexa:records") + search)
            self.assertContains(page, "NetBox")
        self.assertEqual(page.status_code, 200)

    def test_setting_it(self):
        user = get_user_model().objects.create_superuser("boss", "b@example.com", "x")
        self.client.force_login(user)
        self.client.post(self.target.get_absolute_url(), {"mode": "all", "group": "  NetBox "})
        self.target.refresh_from_db()
        self.assertEqual(self.target.group, "NetBox")
