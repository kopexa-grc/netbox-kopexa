from unittest import mock

import kopexa
from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, override_settings

from .. import KopexaConfig, client, models, runner


class ConnectTest(SimpleTestCase):
    def options(self):
        connection = models.Connection(app_id="1", installation_id="a")
        with mock.patch.object(client, "load_key"), mock.patch.object(client.kopexa, "Kopexa") as made:
            client.connect(connection)
        return made.call_args.kwargs

    @override_settings(HTTP_PROXIES={"http": None, "https": None})
    def test_netbox_docker_names_proxies_without_an_address(self):
        self.assertFalse(self.options()["proxies"])

    @override_settings(HTTP_PROXIES={"http": None, "https": "http://proxy.example.com:3128"})
    def test_a_proxy_is_used(self):
        self.assertEqual(self.options()["proxies"], {"https": "http://proxy.example.com:3128"})

    def test_a_failure_shown_to_a_person_is_in_the_log(self):
        with self.assertLogs("netbox.plugins.netbox_kopexa", "WARNING") as log:
            text = client.explain(kopexa.ConfigurationError("api_url must be https"))
        self.assertEqual(text, client.PROBLEMS["settings"])
        self.assertIn("api_url must be https", log.output[0])

    @override_settings(ISOLATED_DEPLOYMENT=True)
    def test_an_isolated_netbox_contacts_nobody(self):
        self.assertIsNone(runner.active())
        with self.assertRaises(client.IsolatedError) as raised:
            self.options()
        self.assertEqual(client.problem(raised.exception), "isolated")

    def test_wrong_settings_stop_netbox_from_starting(self):
        KopexaConfig.validate({"enabled": False}, "4.7.0")
        for wrong in ({"enabled": "False"}, {"enabeld": False}):
            with self.assertRaises(ImproperlyConfigured):
                KopexaConfig.validate(dict(wrong), "4.7.0")
