import base64
import html
import json
import struct
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, parse_qsl, urlsplit

import kopexa
from core.models import ObjectType
from django.contrib.auth import get_user_model
from django.urls import reverse
from users.models import ObjectPermission

from .. import client, connect
from ..models import Connection, SyncRecord, Target
from .base import SyncCase

SPACES = [{"name": "spaces/s", "title": "ISMS"}, {"name": "spaces/t", "title": "Other"}]


def url(name, **kwargs):
    return reverse(f"plugins:netbox_kopexa:{name}", kwargs=kwargs or None)


class ViewCase(SyncCase):
    def setUp(self):
        super().setUp()
        self.admin = get_user_model().objects.create_user("root", is_superuser=True)
        self.client.force_login(self.admin)

    def text(self, response):
        self.assertEqual(response.status_code, 200)
        return html.unescape(response.content.decode())


class SetupTest(ViewCase):
    def setUp(self):
        super().setUp()
        Connection.objects.all().delete()

    def begin(self):
        self.client.post(url("connect"), secure=True)
        link = self.client.get(url("connect"), secure=True).context["link"]
        return parse_qs(urlsplit(link).fragment)["state"][0]

    def sent_to_kopexa(self, response, app="42", **more):
        """The state a redirect to Kopexa carries."""
        address = urlsplit(response["Location"])
        self.assertEqual(
            address._replace(query="").geturl(), f"{client.setting('app_url')}/apps/{app}/install"
        )
        query = dict(parse_qsl(address.query))
        state = query.pop("state")
        self.assertEqual(query, more)
        return state

    def registered(self):
        """An app is registered, and the browser is on its way to install it."""
        state = self.begin()
        response = self.client.get(url("registered"), {"app_id": "42", "state": state}, secure=True)
        return self.sent_to_kopexa(response)

    def kopexa_says(self, found=None, error=None):
        return mock.patch.object(kopexa.Kopexa, "confirm_setup", return_value=found, side_effect=error)

    def back(self, state=None, **more):
        query = {"installation_id": "in-1", "setup_action": "install", **more}
        if state:
            query = {"setup_code": "ksc_1", "state": state, **query}
        query = {name: value for name, value in query.items() if value is not None}
        response = self.client.get(url("installed"), query, secure=True)
        self.assertEqual(response["Referrer-Policy"], "no-referrer")
        return response

    def refused(self, response, text):
        """An error with a button, and nothing is taken over."""
        self.assertRedirects(response, url("connect"), fetch_redirect_response=False)
        self.assertEqual(Connection.objects.get().installation_id, "")
        page = self.text(self.client.get(url("connect"), secure=True))
        self.assertIn(text, page)
        self.assertIn(url("install"), page)

    def test_a_visit_without_a_proof_goes_to_kopexa_once(self):
        self.registered()
        state = self.sent_to_kopexa(self.back(installation_id="in-7"), installation_id="in-7")
        self.assertEqual(Connection.objects.get().installation_id, "")
        self.refused(self.back(installation_id="in-7"), "right now")
        with self.kopexa_says("in-7") as confirm:
            self.refused(self.back(state), "doesn't match")
            confirm.assert_not_called()

    def test_a_proof_kopexa_could_not_issue(self):
        self.refused(self.back(self.registered(), setup_code=None), "right now")

    def test_a_proof_for_another_browser(self):
        self.registered()
        with self.kopexa_says("in-1") as confirm:
            self.refused(self.back("x" * 43), "doesn't match")
            confirm.assert_not_called()

    def test_a_proof_is_good_once(self):
        state = self.registered()
        with self.kopexa_says("in-1"):
            self.back(state)
            self.assertRedirects(self.back(state), url("connect"), fetch_redirect_response=False)

    def test_a_proof_kopexa_refuses(self):
        for error, text in (
            (kopexa.SetupRefusedError("no", status=400), "couldn't confirm"),
            (kopexa.SetupUnavailableError("no"), "right now"),
            (kopexa.AuthenticationError("no", status=400), "rejected the login"),
            (kopexa.ConnectionError("no"), "Can't reach Kopexa"),
        ):
            Connection.objects.all().delete()
            state = self.registered()
            with self.kopexa_says(error=error):
                self.refused(self.back(state), text)

    def test_the_proof_expires(self):
        state = self.registered()
        later = connect.time.time() + 3601
        with self.kopexa_says("in-1"), mock.patch.object(connect.time, "time", return_value=later):
            self.assertRedirects(self.back(state), url("connect"), fetch_redirect_response=False)
        self.assertEqual(Connection.objects.get().installation_id, "")

    def test_the_setup_belongs_to_the_confirmed_session(self):
        state = self.registered()
        with self.kopexa_says("in-1"):
            self.back(state)
        Target.objects.create(connection=Connection.objects.get(), space="spaces/s", space_name="ISMS")
        other = self.client_class()
        other.force_login(self.admin)
        later = connect.time.time() + 1801
        with mock.patch.object(connect, "spaces", return_value=SPACES) as spaces:
            for browser, now in ((other, connect.time.time()), (self.client, later)):
                with mock.patch.object(connect.time, "time", return_value=now):
                    for response in (browser.get(url("spaces")), browser.post(url("start"))):
                        self.assertRedirects(response, url("connect"), fetch_redirect_response=False)
                    self.assertIn("expired", self.text(browser.get(url("connect"))))
            spaces.assert_not_called()
            self.assertEqual(Connection.objects.get().status, "new")
            self.assertEqual(self.client.get(url("spaces")).status_code, 200)

    def test_the_proof_alone_is_not_enough(self):
        state = self.registered()
        self.client.force_login(get_user_model().objects.create_user("guest"))
        with self.kopexa_says("in-1") as confirm:
            self.client.get(
                url("installed"), {"installation_id": "in-1", "setup_code": "k", "state": state}, secure=True
            )
            confirm.assert_not_called()
        self.assertEqual(Connection.objects.get().installation_id, "")

    def test_the_button_draws_a_new_state(self):
        old = self.registered()
        state = self.sent_to_kopexa(self.client.get(url("install"), secure=True))
        self.assertNotEqual(old, state)
        Connection.objects.update(sealed_key="broken")
        self.assertRedirects(self.client.get(url("install")), url("connect"), fetch_redirect_response=False)
        Connection.objects.update(app_id="")
        self.assertRedirects(self.client.get(url("install")), url("connect"), fetch_redirect_response=False)

    def test_the_registration_names_a_logo_that_exists(self):
        self.begin()
        link = self.client.get(url("connect"), secure=True).context["link"]
        encoded = parse_qs(urlsplit(link).fragment)["manifest"][0]
        manifest = json.loads(base64.urlsafe_b64decode(encoded + "=="))
        self.assertEqual(manifest["permissions"], {"assets": "write"})
        folder, _, path = manifest["logo_url"].partition("/main/")
        self.assertEqual(folder, "https://raw.githubusercontent.com/kopexa-grc/netbox-kopexa")
        image = (Path(connect.__file__).parents[1] / path).read_bytes()
        width, height = struct.unpack(">II", image[16:24])
        self.assertEqual((image[:4], width), (b"\x89PNG", height))

    def test_the_whole_way(self):
        state = self.begin()
        connection = Connection.objects.get()
        self.assertNotIn("PRIVATE", connection.sealed_key)
        response = self.client.get(url("registered"), {"app_id": "42", "state": state}, secure=True)
        state = self.sent_to_kopexa(response)
        before = self.client.session.session_key
        with self.kopexa_says("in-1") as confirm:
            response = self.back(state)
        confirm.assert_called_once_with("ksc_1", state=state)
        self.assertNotEqual(self.client.session.session_key, before)
        self.assertRedirects(response, url("spaces"), fetch_redirect_response=False)
        with mock.patch.object(connect, "spaces", return_value=SPACES):
            self.assertIn("ISMS", self.text(self.client.get(url("spaces"))))
            self.client.post(url("spaces"), {"spaces": ["spaces/s", "spaces/forged"]})
            self.assertFalse(Target.objects.exists())
            self.client.post(url("spaces"), {"spaces": ["spaces/s"]})
        self.assertEqual(Target.objects.get().space_name, "ISMS")
        self.assertEqual(Connection.objects.get().status, "new", "nothing is sent before the start")
        kinds = url("kinds", pk=Target.objects.get().pk)
        self.assertContains(self.client.get(url("overview")), kinds)
        with mock.patch("netbox_kopexa.views.queue") as queue:
            self.client.post(url("start"))
            queue.assert_called_once()
        self.assertEqual(Connection.objects.get().status, "active")
        self.assertTrue(Target.objects.get().started)

    def test_forged_and_repeated_returns(self):
        state = self.begin()
        self.client.get(url("installed"), {"installation_id": "evil"}, secure=True)
        self.assertEqual(Connection.objects.get().installation_id, "")
        self.client.get(url("registered"), {"app_id": "666", "state": "wrong"}, secure=True)
        self.assertEqual(Connection.objects.get().app_id, "")
        self.client.get(url("registered"), {"app_id": "666", "state": state}, secure=True)
        self.assertEqual(Connection.objects.get().app_id, "", "a state is good for one try")

    def test_expired(self):
        state = self.begin()
        with mock.patch.object(connect.time, "time", return_value=connect.time.time() + 3601):
            self.client.get(url("registered"), {"app_id": "42", "state": state}, secure=True)
        self.assertEqual(Connection.objects.get().app_id, "")

    def test_without_https_by_hand(self):
        self.client.post(url("connect"))
        html = self.text(self.client.get(url("connect")))
        self.assertIn("Without HTTPS", html)
        self.assertIn("Kopexa doesn't verify an installation ID", html)
        self.assertNotIn("PRIVATE KEY", html)
        self.client.post(url("manual"), {"app_id": "4x", "installation_id": "i"})
        self.assertEqual(Connection.objects.get().app_id, "")
        self.client.post(url("manual"), {"app_id": "42", "installation_id": "i"})
        self.assertEqual(Connection.objects.get().installation_id, "i")

    def test_start_needs_a_confirmed_space(self):
        self.begin()
        self.client.post(url("start"))
        self.assertEqual(Connection.objects.get().status, "new")

    def test_first_page(self):
        self.assertIn("Connect to Kopexa", self.text(self.client.get(url("overview"))))


class ActiveTest(ViewCase):
    def test_a_return_does_not_touch_an_active_connection(self):
        self.client.get(url("installed"), {"installation_id": "other"})
        self.client.get(url("registered"), {"app_id": "666", "state": "x"})
        self.client.post(url("connect"))
        connection = Connection.objects.get()
        self.assertEqual((connection.app_id, connection.installation_id), ("1", "i"))

    def test_pages(self):
        device = self.device(asset_tag="0815")
        self.kopexa.by_hand(displayName="L", kind="SOFTWARE", internalId="0815")
        self.sync()
        Target.objects.update(held_back=25)
        Connection.objects.update(problem="login")
        overview = self.text(self.client.get(url("overview")))
        self.assertIn("25 objects", overview)
        self.assertIn(str(client.PROBLEMS["login"]), overview)
        self.assertIn(
            "Inventory number 0815", self.text(self.client.get(url("records"), {"state": "rejected"}))
        )
        self.assertIn("Inventory number 0815", self.text(self.client.get(device.get_absolute_url())))
        self.text(self.client.get(url("target", pk=self.target.pk)))
        self.text(self.client.get(url("disconnect")))

    def test_a_changed_installation_leads_to_the_choice_of_spaces(self):
        response = self.client.get(url("installed"), {"installation_id": "other", "setup_action": "update"})
        self.assertRedirects(response, url("spaces"), fetch_redirect_response=False)
        with mock.patch.object(
            connect, "spaces", return_value=[*SPACES, {"name": "spaces/new", "title": "New"}]
        ):
            html = self.text(self.client.get(url("spaces")))
            self.assertIn("New", html)
            self.assertIn(f"{client.setting('app_url')}/apps/1/install", html)
            self.assertEqual(Target.objects.count(), 1, "a new space waits for a person")
            response = self.client.post(url("spaces"), {"spaces": ["spaces/s", "spaces/new"]})
        new = Target.objects.get(space="spaces/new")
        self.assertRedirects(response, url("target", pk=new.pk))
        self.assertFalse(new.started, "first a person looks at the selection")
        self.assertIn("New is not synced yet", self.text(self.client.get(url("overview"))))
        self.assertContains(self.client.get(url("overview")), url("kinds", pk=new.pk))
        Connection.objects.update(status="new")
        html = self.text(self.client.get(url("overview")))
        self.assertIn("Asset types in New", html, "with several spaces each has its button")
        Connection.objects.update(status="active")
        with mock.patch("netbox_kopexa.views.queue") as queue:
            self.client.post(url("start_target", pk=new.pk))
            queue.assert_called_once()
        self.assertTrue(Target.objects.get(space="spaces/new").started)
        self.assertEqual(Connection.objects.get().installation_id, "i")

    def test_missing_access_shows_the_way_to_kopexa(self):
        for problem, shown in (("permission", True), ("space", True), ("network", False)):
            Connection.objects.update(problem=problem)
            html = self.text(self.client.get(url("overview")))
            self.assertEqual("/apps/1/install" in html, shown, problem)

    def test_settings_pages(self):
        Connection.objects.update(sealed_key="broken")
        self.assertIn("Every day", self.text(self.client.get(url("settings"))))
        self.assertIn("Space", self.text(self.client.get(url("settings_spaces"))))
        html = self.text(self.client.get(url("settings_connection")))
        self.assertIn(client.setting("api_url"), html)
        self.assertNotIn("broken", html, "never the key")
        self.assertIn("developers.kopexa.com", self.text(self.client.get(url("overview"))))

    def test_wrong_settings_stay_on_the_page(self):
        self.assertEqual(self.client.post(url("settings"), {"interval": "5"}).status_code, 200)
        self.assertEqual(Connection.objects.get().interval, 24)

    def test_try_the_connection(self):
        with mock.patch.object(connect, "spaces", return_value=SPACES):
            html = self.text(self.client.post(url("settings_connection"), follow=True))
        self.assertIn("ISMS, Other", html)
        with mock.patch.object(connect, "spaces", side_effect=kopexa.ConnectionError("x")):
            html = self.text(self.client.post(url("settings_connection"), follow=True))
        self.assertIn(str(client.PROBLEMS["network"]), html)

    def test_search(self):
        self.device("alpha")
        self.device("beta")
        self.sync()
        html = self.text(self.client.get(url("records"), {"q": "alp"}))
        self.assertIn("alpha", html)
        self.assertNotIn("beta", html)
        self.assertNotIn("alpha", self.text(self.client.get(url("records"), {"type": "dcim.site"})))

    def test_search_does_not_find_what_a_person_may_not_see(self):
        self.device("secret-host", asset_tag="SECRET-TAG")
        self.sync()
        user = get_user_model().objects.create_user("viewer")
        permission = ObjectPermission.objects.create(name="kopexa", actions=["view"])
        permission.object_types.add(ObjectType.objects.get_for_model(Connection))
        permission.users.add(user)
        self.client.force_login(user)
        self.assertIn("Hidden", self.text(self.client.get(url("records"))))
        SyncRecord.objects.filter(label="secret-host").update(
            state="rejected", rejection="UPSERT_REJECTION_INTERNAL_ID_IN_USE"
        )
        html = self.text(self.client.get(url("records")))
        self.assertIn("This inventory number", html)
        self.assertNotIn("SECRET-TAG", html)
        found = self.client.get(url("records"), {"q": "secret"})
        self.assertEqual(found.context["paginator"].count, 0)

    def test_brake_needs_the_number_that_was_shown(self):
        Target.objects.update(held_back=25)
        with mock.patch("netbox_kopexa.views.queue"):
            self.client.post(url("release", pk=self.target.pk), {"count": "24"})
            self.assertFalse(Target.objects.get().release_brake)
            self.client.post(url("release", pk=self.target.pk), {"count": "25"})
            self.assertTrue(Target.objects.get().release_brake)

    def test_selection(self):
        page = url("target", pk=self.target.pk)
        self.client.post(page, {"mode": "role", "sites": [self.site.pk]})
        self.assertEqual(Target.objects.get().mode, "all", "by role without a role")
        self.client.post(page, {"mode": "role", "roles": [self.role.pk], "sites": [self.site.pk]})
        target = Target.objects.get()
        self.assertEqual((target.mode, sorted(target.restricted)), ("role", ["roles", "sites"]))
        self.client.post(page, {"mode": "all", "roles": [self.role.pk]})
        target = Target.objects.get()
        self.assertEqual((target.restricted, target.roles.count()), ([], 0))

    def test_kinds(self):
        self.device()
        api = mock.MagicMock()
        api.__enter__.return_value.asset_kinds.list.return_value = [
            {"slug": "SERVER", "displayName": "Server"}
        ]
        with mock.patch.object(client, "connect", return_value=api):
            page = url("kinds", pk=self.target.pk)
            self.assertIn("Server", self.text(self.client.get(page)))
            self.client.post(page, {f"role_{self.role.pk}": "SERVER"})
        self.assertEqual(Target.objects.get().kinds, {str(self.role.pk): "SERVER"})

    def test_kopexa_out_of_reach(self):
        with mock.patch.object(client, "connect", side_effect=kopexa.ConnectionError("x")):
            self.assertEqual(self.client.get(url("kinds", pk=self.target.pk)).status_code, 302)
            self.assertEqual(self.client.get(url("spaces")).status_code, 302)

    def test_settings_do_not_undo_a_running_sync(self):
        self.client.post(url("settings"), {"interval": "6", "report_created": "on"})
        connection = Connection.objects.get()
        self.assertEqual((connection.interval, connection.report_deleted), (6, False))

    def test_disconnect(self):
        self.device()
        self.sync()
        self.client.post(url("disconnect"))
        self.assertFalse(Connection.objects.exists() or SyncRecord.objects.exists())


class PermissionTest(ViewCase):
    def test_nobody_without_the_permission(self):
        self.client.force_login(get_user_model().objects.create_user("guest"))
        pages = [
            url(name)
            for name in (
                "overview",
                "connect",
                "registered",
                "installed",
                "spaces",
                "records",
                "disconnect",
                "settings",
                "settings_spaces",
                "settings_status",
                "settings_connection",
            )
        ]
        pages += [url("target", pk=self.target.pk), url("kinds", pk=self.target.pk)]
        for page in pages:
            self.assertEqual(self.client.get(page).status_code, 403, page)
        for name in (
            "connect",
            "manual",
            "spaces",
            "start",
            "sync",
            "settings",
            "settings_connection",
            "reconnect",
            "reinstalled",
            "disconnect",
        ):
            self.assertEqual(self.client.post(url(name)).status_code, 403, name)
        for name in ("release", "start_target"):
            self.assertEqual(self.client.post(url(name, pk=self.target.pk)).status_code, 403, name)
        self.client.logout()
        self.assertEqual(self.client.get(url("overview")).status_code, 302)
        self.assertTrue(Connection.objects.exists())
