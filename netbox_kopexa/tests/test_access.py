"""Access that is taken away in Kopexa, and what happens when it is given back."""

from datetime import timedelta
from unittest import mock
from urllib.parse import parse_qs, urlsplit

import kopexa
from django.utils import timezone

from .. import client, connect, runner
from ..models import Connection, PendingChange, SyncRecord, Target
from .base import SyncCase
from .test_views import SPACES, ViewCase, url


class WithdrawnTest(SyncCase):
    def setUp(self):
        super().setUp()
        self.other = Target.objects.create(
            connection=self.connection, space="spaces/t", space_name="Two", started=True
        )
        self.reached: list[str] = []
        self.lost: set[str] = set()
        self.error: Exception | None = None
        store = self.kopexa.batch_upsert

        def gate(space, records, **options):
            if self.error:
                raise self.error
            if space in self.lost:
                raise kopexa.NotFoundError("no such space", status=404)
            self.reached.append(space)
            return store(space, records, **options)

        self.kopexa.assets.batch_upsert = gate

    def test_a_space_taken_away_and_given_back(self):
        device = self.device()
        self.sync()
        self.lost = {"spaces/s"}
        self.reached.clear()
        device.name = "renamed"
        device.save()
        PendingChange.objects.create(type="dcim.device", object_id=device.pk)
        self.sync(full=False)
        self.assertEqual(set(self.reached), {"spaces/t"}, "the other space goes on")
        self.assertEqual(self.connection.problem, "space")
        self.assertIsNotNone(self.target.unreachable)
        self.assertEqual(self.target.records.count(), 2, "nothing is forgotten")
        self.assertFalse(self.kopexa.named("renamed").get("status") == "ASSET_STATUS_DISPOSED")

        self.assertFalse(runner.due(self.connection), "not every five minutes")
        Target.objects.filter(pk=self.target.pk).update(unreachable=timezone.now() - timedelta(hours=2))
        self.assertTrue(runner.due(self.connection))

        self.lost = set()
        self.reached.clear()
        self.sync(full=False)
        self.assertIn("spaces/s", self.reached, "catches up by itself")
        self.assertIsNone(self.target.unreachable)
        self.assertEqual(self.connection.problem, "")
        self.assertEqual(self.target.records.get(type="dcim.device").label, "renamed")

    def test_deleted_while_the_space_was_away(self):
        device = self.device()
        self.sync()
        self.lost = {"spaces/s"}
        device.delete()
        PendingChange.objects.create(type="dcim.device", object_id=1, deleted=True)
        self.sync(full=False)
        self.lost = set()
        self.sync(full=False)
        self.assertEqual(self.target.records.get(type="dcim.device").state, "disposed")

    def test_every_space_taken_away(self):
        self.device()
        self.lost = {"spaces/s", "spaces/t"}
        self.sync()
        self.assertEqual(self.connection.problem, "space")
        self.assertEqual(Target.objects.filter(unreachable=None).count(), 0)

    def test_permission_key_or_installation_taken_away(self):
        device = self.device()
        self.sync()
        before = SyncRecord.objects.count()
        for error, code in (
            (kopexa.PermissionDeniedError("no", status=403), "permission"),
            (kopexa.AuthenticationError("no", status=401), "login"),
        ):
            self.error = error
            PendingChange.objects.create(type="dcim.device", object_id=device.pk)
            with self.assertRaises(type(error)):
                self.sync(full=False)
            connection = Connection.objects.get()
            self.assertEqual(connection.problem, code)
            self.assertFalse(runner.due(connection), "no knocking every five minutes")
            self.assertTrue(PendingChange.objects.exists(), "the change waits")
            self.assertEqual(SyncRecord.objects.count(), before)
            Connection.objects.update(paused_until=timezone.now() - timedelta(minutes=1))
            self.assertTrue(runner.due(Connection.objects.get()), "tries again by itself")
            self.error = None
            self.connection.refresh_from_db()
            self.sync(full=False)
            self.assertEqual(self.connection.problem, "")
            self.assertFalse(PendingChange.objects.exists())


class AgainTest(ViewCase):
    def test_the_app_was_installed_again(self):
        Connection.objects.update(problem="login", paused_until=timezone.now() + timedelta(hours=1))
        with (
            mock.patch.object(connect, "spaces", return_value=SPACES),
            mock.patch("netbox_kopexa.views.queue") as queue,
        ):
            response = self.client.post(url("reinstalled"), {"installation_id": "in-2"})
            queue.assert_called_once()
        self.assertRedirects(response, url("spaces"), fetch_redirect_response=False)
        connection = Connection.objects.get()
        self.assertEqual((connection.installation_id, connection.problem), ("in-2", ""))
        self.assertFalse(connection.paused)

    def test_an_installation_kopexa_does_not_accept_changes_nothing(self):
        with mock.patch.object(connect, "spaces", side_effect=kopexa.AuthenticationError("no", status=401)):
            self.client.post(url("reinstalled"), {"installation_id": "in-2"})
        self.client.post(url("reinstalled"), {"installation_id": "in 2"})
        self.assertEqual(Connection.objects.get().installation_id, "i")

    def again(self, app_id):
        self.client.post(url("reconnect"))
        connection = Connection.objects.get()
        self.assertEqual((connection.status, connection.app_id), ("new", ""))
        self.assertIsNone(runner.active(), "nothing is sent meanwhile")
        self.client.post(url("manual"), {"app_id": app_id, "installation_id": "in-2"})
        with mock.patch("netbox_kopexa.views.queue"):
            self.client.post(url("start"))
        self.assertEqual(Connection.objects.get().status, "active")

    def test_a_new_key_for_the_same_app_keeps_everything(self):
        self.device()
        self.sync()
        Connection.objects.update(records_app_id="1")
        Target.objects.update(kinds={"1": "SERVER"}, mode="tag")
        key, count = Connection.objects.get().public_key, SyncRecord.objects.count()
        self.client.post(url("reconnect"))
        self.assertIn("previously connected to app 1", self.text(self.client.get(url("connect"))))
        self.again("1")
        target = Target.objects.get()
        self.assertEqual((target.mode, target.kinds), ("tag", {"1": "SERVER"}))
        self.assertEqual(SyncRecord.objects.count(), count)
        self.assertNotEqual(Connection.objects.get().public_key, key)

    def back(self, app_id, spaces):
        """Connects again and returns from Kopexa with this app."""
        Connection.objects.update(records_app_id="1")
        self.client.post(url("reconnect"), secure=True)
        page = self.client.get(url("connect"), secure=True)
        state = parse_qs(urlsplit(page.context["link"]).fragment)["state"][0]
        with mock.patch.object(connect, "spaces", **spaces) as asked:
            response = self.client.get(url("registered"), {"app_id": app_id, "state": state}, secure=True)
        connection = Connection.objects.get()
        self.assertEqual((connection.app_id, connection.status), (app_id, "new"))
        return response["Location"].partition("?")[0], connection.installation_id, asked.called

    def test_an_app_that_is_still_installed_needs_no_second_visit(self):
        self.assertEqual(self.back("1", {"return_value": SPACES}), (url("spaces"), "i", True))

    def test_the_kept_installation_is_gone(self):
        link = f"{client.setting('app_url')}/apps/1/install"
        gone = {"side_effect": kopexa.AuthenticationError("no", status=401)}
        self.assertEqual(self.back("1", gone), (link, "", True))

    def test_a_failure_on_the_way_forgets_nothing(self):
        gone = {"side_effect": kopexa.ConnectionError("x")}
        self.assertEqual(self.back("1", gone), (url("spaces"), "i", True))

    def test_the_installation_of_another_app_is_not_tried(self):
        link = f"{client.setting('app_url')}/apps/2/install"
        self.assertEqual(self.back("2", {"return_value": SPACES}), (link, "", False))

    def test_the_kept_installation_starts_nothing_by_itself(self):
        Connection.objects.update(records_app_id="1")
        self.client.post(url("reconnect"))
        self.client.post(url("start"))
        self.assertEqual(Connection.objects.get().status, "new")
        self.assertEqual(self.client.get(url("spaces")).status_code, 302)
        html = self.text(self.client.get(url("connect")))
        self.assertIn('value="i"', html, "filled in for the way by hand")
        self.assertNotIn(url("spaces"), html)
        Connection.objects.update(app_id="1")
        html = self.text(self.client.get(url("connect")))
        self.assertNotIn(url("spaces"), html, "nobody confirmed this session")
        self.assertIn(url("install"), html)

    def test_another_app_starts_without_the_old_records(self):
        self.device()
        self.sync()
        Connection.objects.update(records_app_id="1")
        self.again("2")
        self.assertEqual(SyncRecord.objects.count(), 0)
        self.assertEqual(Connection.objects.get().records_app_id, "2")

    def test_testing_the_connection_ends_the_pause(self):
        Connection.objects.update(problem="login", paused_until=timezone.now() + timedelta(hours=1))
        with (
            mock.patch.object(connect, "spaces", return_value=SPACES),
            mock.patch("netbox_kopexa.views.queue") as queue,
        ):
            self.client.post(url("settings_connection"))
            queue.assert_called_once()
        self.assertTrue(runner.due(Connection.objects.get()))

    def test_a_lost_space_is_named(self):
        Target.objects.update(unreachable=timezone.now())
        for page in ("overview", "settings_spaces"):
            self.assertIn("No access", self.text(self.client.get(url(page))), page)
