from datetime import UTC, datetime

from dcim.models import Device, DeviceRole, DeviceType, Manufacturer, Rack, Site
from django.test import SimpleTestCase

from .. import mapping as m
from ..crypto import Unreadable, seal, unseal

CREATED = datetime(2024, 3, 11, 10, 40, tzinfo=UTC)


def device(**values):
    maker = Manufacturer(name="Dell")
    values = {
        "pk": 7,
        "name": "srv1",
        "device_type": DeviceType(manufacturer=maker, model="R750"),
        "role": DeviceRole(name="Server"),
        "site": Site(name="Berlin"),
        "created": CREATED,
        **values,
    }
    return Device(**values)


def record(obj, **options):
    return m.record(obj, m.DEVICE, path=lambda pk: "House A / Room 1", **options)


class MappingTest(SimpleTestCase):
    def test_device(self):
        obj = device(serial="S1", asset_tag="0815", location_id=3, rack=Rack(name="R12"), position=12.0)
        self.assertEqual(
            record(obj, url="https://n/d/7/"),
            {
                "externalType": "dcim.device",
                "externalId": "7-1710153600",
                "displayName": "srv1",
                "internalId": "0815",
                "serial": "S1",
                "manufacturer": "Dell",
                "model": "R750",
                "location": "Berlin / House A / Room 1 / R12, U12",
                "externalUrl": "https://n/d/7/",
                "onCreate": {"description": "- Role: Server\n- [NetBox](https://n/d/7/)"},
            },
        )

    def test_half_units_are_kept(self):
        self.assertTrue(record(device(rack=Rack(name="R"), position=12.5))["location"].endswith("U12.5"))

    def test_device_without_a_name(self):
        for values, name in (
            ({"asset_tag": "0815", "serial": "S1"}, "Dell R750 (0815)"),
            ({"serial": "S1"}, "Dell R750 (S1)"),
            ({}, "Dell R750 (#7)"),
        ):
            self.assertEqual(record(device(name=None, **values))["displayName"], name)

    def test_object_without_creation_time(self):
        self.assertEqual(m.external_id(7, None), "7")

    def test_long_and_untidy_text(self):
        name = record(device(name="x" * 64, serial="  a\n b "))
        self.assertEqual(name["serial"], "a b")
        self.assertEqual(len(m._cut("ä" * 300)), 255)

    def test_only_links_kopexa_takes(self):
        self.assertEqual(record(device(), url="http://n/d/7/")["externalUrl"], "http://n/d/7/")
        for url in ("ftp://n/d/7/", "", "https://n/" + "x" * 2048):
            self.assertNotIn("externalUrl", record(device(), url=url))

    def test_description_is_no_markup(self):
        text = record(device(description="[x](javascript:1) <b>\n# y"))["onCreate"]["description"]
        self.assertTrue(text.startswith(r"\[x\](javascript:1) \<b\> \# y"))

    def test_only_sent_values_are_cleared(self):
        new = {"serial": "S2"}
        self.assertEqual(m.with_cleared(new, ["serial", "os"]), {"serial": "S2", "os": ""})


class CryptoTest(SimpleTestCase):
    def test_round_trip_and_wrong_secret(self):
        sealed = seal("secret text", "a" * 50)
        self.assertNotIn("secret", sealed)
        self.assertEqual(unseal(sealed, "a" * 50), "secret text")
        for value, secret in ((sealed, "b" * 50), (sealed[:-8], "a" * 50), ("", "a" * 50), ("ü", "a" * 50)):
            with self.assertRaises(Unreadable):
                unseal(value, secret)
