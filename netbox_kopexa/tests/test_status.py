"""Which status an asset gets in Kopexa for its status in NetBox."""

import contextlib
from unittest import mock

from dcim.models import Device, Site

from ..models import Connection, PendingChange, SyncRecord, Target
from .base import SyncCase
from .test_views import ViewCase, url

ACTIVE, DRAFT, FAILED, OFF, DISPOSED = (
    f"ASSET_STATUS_{name}" for name in ("ACTIVE", "DRAFT", "ACTION_REQUIRED", "OUT_OF_ORDER", "DISPOSED")
)


class StatusTest(SyncCase):
    def map(self, **statuses):
        Connection.objects.update(statuses=statuses)

    def status(self, name="srv1"):
        return self.kopexa.named(name)["status"]

    def change(self, device, status, *, full=False):
        device.status = status
        device.save()
        PendingChange.objects.create(type="dcim.device", object_id=device.pk)
        self.sync(full=full)

    def test_nothing_is_sent_without_a_mapping(self):
        device = self.device(status="active")
        self.sync()
        self.kopexa.named("srv1")["status"] = OFF
        self.change(device, "failed")
        self.assertEqual(self.status(), OFF)
        self.assertFalse([r for r in self.kopexa.sent if "status" in r])

    def test_an_outage_and_back(self):
        self.map(active="ACTIVE", failed="ACTION_REQUIRED", offline="OUT_OF_ORDER")
        device = self.device(status="active")
        self.sync()
        self.assertEqual(self.status(), ACTIVE)
        for netbox, kopexa in (("failed", FAILED), ("offline", OFF), ("active", ACTIVE)):
            self.change(device, netbox)
            self.assertEqual(self.status(), kopexa)

    def test_what_a_person_sets_stays_until_netbox_changes(self):
        self.map(active="ACTIVE", failed="ACTION_REQUIRED")
        device = self.device(status="active")
        self.sync()
        self.kopexa.named("srv1")["status"] = OFF
        self.sync()
        self.assertEqual(self.status(), OFF)
        self.change(device, "failed")
        self.assertEqual(self.status(), FAILED)

    def test_a_new_mapping_reaches_what_is_there(self):
        self.device(status="active")
        self.vm(status="active")
        self.sync()
        self.assertEqual(self.status(), DRAFT)
        self.map(active="ACTIVE")
        self.sync()
        for name in ("srv1", "vm1", "prod", "Berlin"):
            self.assertEqual(self.status(name), ACTIVE, name)
        self.map()
        self.sync()
        self.assertEqual(self.status(), ACTIVE, "a removed mapping takes nothing back")
        self.kopexa.named("srv1")["status"] = OFF
        self.map(active="ACTIVE")
        self.sync()
        self.assertEqual(self.status(), ACTIVE, "mapped again counts again")

    def test_places_have_their_own_status(self):
        self.map(retired="DISPOSED")
        self.device()
        Site.objects.filter(pk=self.site.pk).update(status="retired")
        self.sync()
        self.assertEqual((self.status("Berlin"), self.status()), (DISPOSED, DRAFT))

    def test_planned(self):
        self.device(status="planned")
        self.sync()
        self.assertEqual(self.kopexa.by_type("dcim.device"), [])
        self.map(planned="DRAFT")
        self.sync()
        self.assertEqual(self.status(), DRAFT)

    def test_disposed_but_still_in_netbox(self):
        self.map(decommissioning="DISPOSED", active="ACTIVE")
        device = self.device(status="decommissioning", asset_tag="1")
        self.sync()
        self.assertEqual((self.status(), self.kopexa.parents("srv1")), (DISPOSED, []))
        self.assertEqual(self.row(device).state, "synced")
        calls = len(self.kopexa.calls)
        self.sync()
        self.assertFalse([r for call in self.kopexa.calls[calls:] for r in call if "status" in r])
        self.change(device, "active")
        self.assertEqual((self.status(), self.kopexa.parents("srv1")), (ACTIVE, ["Berlin"]))
        self.change(device, "decommissioning")
        pk = device.pk
        device.delete()
        self.sync()
        self.assertEqual(SyncRecord.objects.get(type="dcim.device", object_id=pk).state, "disposed")

    def test_back_after_it_was_deleted(self):
        self.map(active="ACTIVE")
        device = self.device(status="active")
        self.sync()
        pk, created = device.pk, device.created
        device.delete()
        self.sync()
        self.assertEqual(self.status(), DISPOSED)
        again = self.device(pk=pk, status="active")
        Device.objects.filter(pk=again.pk).update(created=created)
        self.sync()
        self.assertEqual(self.status(), ACTIVE)

    def test_a_kopexa_that_refuses_the_status_gets_the_rest(self):
        self.kopexa.refused_statuses = {ACTIVE}
        self.map(active="ACTIVE", failed="ACTION_REQUIRED")
        self.device(status="active", serial="S1")
        self.device("srv2", status="failed")
        self.sync()
        self.assertEqual((self.status(), self.kopexa.named("srv1")["serial"]), (DRAFT, "S1"))
        self.assertEqual(self.status("srv2"), FAILED)
        self.assertFalse(SyncRecord.objects.filter(state="rejected").exists())
        self.kopexa.refused_statuses = set()
        self.sync()
        self.assertEqual(self.status(), ACTIVE, "tried again with the next full sync")

    def test_the_main_group_is_active(self):
        Target.objects.update(group="NetBox")
        self.device()
        self.sync()
        self.assertEqual((self.status("NetBox"), self.status()), (ACTIVE, DRAFT))
        self.kopexa.named("NetBox")["status"] = OFF
        self.sync()
        self.assertEqual(self.status("NetBox"), OFF, "a manual change is kept")
        Target.objects.update(group="")
        self.sync()
        self.assertEqual(self.status("NetBox"), DISPOSED)
        Target.objects.update(group="NetBox")
        self.sync()
        self.assertEqual(self.status("NetBox"), ACTIVE)

    def test_a_group_from_an_earlier_version_becomes_active(self):
        Target.objects.update(group="NetBox")
        self.device()
        self.sync()
        SyncRecord.objects.filter(type="kopexa.group").update(status="")
        self.kopexa.named("NetBox")["status"] = DRAFT
        self.sync()
        self.assertEqual(self.status("NetBox"), ACTIVE)

    def test_a_lost_answer_does_not_lose_the_status(self):
        self.map(active="ACTIVE", failed="ACTION_REQUIRED")
        device = self.device(status="active")
        self.sync()
        Device.objects.filter(pk=device.pk).update(status="failed")
        self.kopexa.fail_on_call[len(self.kopexa.calls) + 1] = RuntimeError("lost")
        with contextlib.suppress(RuntimeError):
            self.sync()
        Connection.objects.update(paused_until=None)
        self.sync()
        self.assertEqual(self.status(), FAILED)


class StatusPageTest(ViewCase):
    def test_page(self):
        html = self.text(self.client.get(url("settings_status")))
        for status in ("offline", "inventory", "paused", "staging", "retired"):
            self.assertIn(f"status_{status}", html)
        self.assertNotIn("selected>Active", html)
        self.client.get(url("settings_status"), {"suggest": "1"})
        self.assertEqual(Connection.objects.get().statuses, {}, "a suggestion is not saved")

    def test_save(self):
        with mock.patch("netbox_kopexa.views.queue") as queue:
            self.client.post(url("settings_status"), {"status_active": "ACTIVE", "status_failed": ""})
            queue.assert_called_once()
        connection = Connection.objects.get()
        self.assertEqual((connection.statuses, connection.dispose_deleted), ({"active": "ACTIVE"}, False))
        self.assertTrue(PendingChange.objects.filter(type=PendingChange.FULL).exists())

    def test_nonsense_is_refused(self):
        self.client.post(url("settings_status"), {"status_active": "GONE", "status_x": "ACTIVE"})
        self.assertEqual(Connection.objects.get().statuses, {})

    def test_other_settings_leave_it_alone(self):
        Connection.objects.update(statuses={"active": "ACTIVE"}, dispose_deleted=False)
        self.client.post(url("settings"), {"interval": "6"})
        connection = Connection.objects.get()
        self.assertEqual((connection.statuses, connection.dispose_deleted), ({"active": "ACTIVE"}, False))
