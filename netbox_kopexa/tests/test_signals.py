from datetime import timedelta
from unittest import mock

from core.models import Job
from dcim.models import Device
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from .. import jobs, signals
from ..models import Connection, PendingChange
from .base import SyncCase


class SignalTest(SyncCase):
    def pending(self):
        return list(PendingChange.objects.values_list("type", "deleted"))

    def test_created_changed_deleted(self):
        with self.captureOnCommitCallbacks(execute=True):
            device = self.device()
        device.save()
        device.delete()
        self.assertEqual(
            self.pending(), [("dcim.device", False), ("dcim.device", False), ("dcim.device", True)]
        )
        job = Job.objects.get(name="Kopexa sync")
        self.assertEqual(job.status, "scheduled")

    def test_a_bulk_edit_queues_one_job(self):
        with self.captureOnCommitCallbacks(execute=True):
            for n in range(20):
                self.device(f"d{n}")
        self.assertEqual(Job.objects.filter(name="Kopexa sync").count(), 1)

    def test_switches(self):
        Connection.objects.update(report_created=False, report_changed=False, report_deleted=False)
        device = self.device()
        device.save()
        self.site.save()
        device.delete()
        self.assertEqual(self.pending(), [])

    def test_a_shared_object_asks_for_a_full_sync(self):
        self.linux.save()
        self.assertEqual(self.pending(), [("full", False)])

    def test_saving_a_shared_object_touches_no_shared_row(self):
        """An update would make people wait for each other, up to a deadlock."""
        with CaptureQueriesContext(connection) as queries:
            self.site.save()
        own = [q["sql"] for q in queries if "netbox_kopexa_" in q["sql"]]
        self.assertTrue(own)
        self.assertFalse([sql for sql in own if sql.startswith("UPDATE") or "FOR UPDATE" in sql])

    def test_nothing_without_a_connection(self):
        Connection.objects.update(status="new")
        self.device()
        self.assertEqual(self.pending(), [])

    def test_nothing_when_switched_off(self):
        with mock.patch("netbox_kopexa.client.setting", return_value=False):
            self.device()
        self.assertEqual(self.pending(), [])

    def test_nothing_in_a_branch(self):
        with mock.patch.object(signals, "in_branch", return_value=True):
            self.device()
        self.assertEqual(self.pending(), [])

    def test_a_failure_never_stops_netbox(self):
        with (
            mock.patch.object(PendingChange.objects, "create", side_effect=RuntimeError),
            self.assertLogs("netbox.plugins.netbox_kopexa", "ERROR"),
        ):
            self.device()
        self.assertTrue(Device.objects.filter(name="srv1").exists())

    def test_a_database_error_never_stops_netbox(self):
        def broken(**values):
            from django.db import connection

            connection.cursor().execute("SELECT no_such_column")

        with (
            mock.patch.object(PendingChange.objects, "create", side_effect=broken),
            self.assertLogs("netbox.plugins.netbox_kopexa", "ERROR"),
        ):
            self.device()
        self.assertTrue(Device.objects.filter(name="srv1").exists())


class JobTest(SyncCase):
    def run_job(self, cls=jobs.SyncJob):
        job = Job.objects.create(name="t", job_id="00000000-0000-0000-0000-000000000001")
        try:
            cls(job).run()
        finally:
            job.delete()

    def test_change_during_a_run_gets_its_own_job(self):
        self.device("a")

        def run(connection, log):
            self.device("b")

        with (
            mock.patch("netbox_kopexa.runner.run", side_effect=run),
            self.captureOnCommitCallbacks(execute=True),
        ):
            jobs.queue(delay=60)
            self.run_job()
        self.assertEqual(Job.objects.filter(name="Kopexa sync").count(), 2)

    def test_schedule(self):
        with mock.patch.object(jobs, "queue") as queue:
            self.run_job(jobs.TickJob)
            queue.assert_called_once()
            queue.reset_mock()
            Connection.objects.update(last_full=timezone.now())
            PendingChange.objects.all().delete()
            self.run_job(jobs.TickJob)
            PendingChange.objects.create(type="dcim.device", object_id=1)
            Connection.objects.update(paused_until=timezone.now() + timedelta(hours=1))
            self.run_job(jobs.TickJob)
            queue.assert_not_called()

    def test_sync_now_overtakes_a_waiting_job(self):
        with self.captureOnCommitCallbacks(execute=True):
            jobs.queue(delay=60)
            jobs.queue()
            jobs.queue()
        self.assertEqual(
            sorted(Job.objects.filter(name="Kopexa sync").values_list("status", flat=True)),
            ["pending", "scheduled"],
        )
