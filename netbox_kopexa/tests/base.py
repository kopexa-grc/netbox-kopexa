import logging

from dcim.models import Device, DeviceRole, DeviceType, Location, Manufacturer, Platform, Rack, Site
from django.core.cache import cache
from django.test import TestCase
from virtualization.models import Cluster, ClusterType, VirtualMachine

from ..models import Connection, PendingChange, SyncRecord, Target
from ..runner import run
from .fake import FakeKopexa

log = logging.getLogger("netbox_kopexa.tests")


class SyncCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        maker = Manufacturer.objects.create(name="Dell", slug="dell")
        cls.type = DeviceType.objects.create(manufacturer=maker, model="R750", slug="r750")
        cls.role = DeviceRole.objects.create(name="Server", slug="server")
        cls.site = Site.objects.create(name="Berlin", slug="berlin")
        cls.building = Location.objects.create(name="House A", slug="a", site=cls.site)
        cls.room = Location.objects.create(name="Room 1", slug="r1", site=cls.site, parent=cls.building)
        cls.rack = Rack.objects.create(name="R12", site=cls.site, location=cls.room)
        cls.linux = Platform.objects.create(name="Debian 13", slug="debian-13")
        cls.cluster = Cluster.objects.create(
            name="prod", type=ClusterType.objects.create(name="Proxmox", slug="proxmox"), scope=cls.site
        )

    def setUp(self):
        cache.clear()
        self.connection = Connection.objects.create(
            status="active", app_id="1", installation_id="i", base_url="https://netbox.example.com"
        )
        self.target = Target.objects.create(
            connection=self.connection, space="spaces/s", space_name="Space", started=True
        )
        self.kopexa = FakeKopexa()

    def device(self, name="srv1", **values):
        values = {"device_type": self.type, "role": self.role, "site": self.site, **values}
        return Device.objects.create(name=name, **values)

    def vm(self, name="vm1", **values):
        return VirtualMachine.objects.create(name=name, cluster=self.cluster, **values)

    def sync(self, *, full=True):
        """One run. Changes made by the test itself are pending rows, as in real life."""
        if full:
            PendingChange.request_full()
        self.connection.refresh_from_db()
        run(self.connection, log, api=self.kopexa)
        self.connection.refresh_from_db()
        self.target.refresh_from_db()

    def row(self, obj):
        return SyncRecord.objects.get(type=obj._meta.label_lower, object_id=obj.pk)
