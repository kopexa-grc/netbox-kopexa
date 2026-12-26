"""Example data: dev/manage.sh shell < dev/seed.py"""

from dcim.models import *
from tenancy.models import Tenant
from virtualization.models import *

maker, _ = Manufacturer.objects.get_or_create(name="Dell", slug="dell")
cisco, _ = Manufacturer.objects.get_or_create(name="Cisco", slug="cisco")
server_type, _ = DeviceType.objects.get_or_create(manufacturer=maker, model="PowerEdge R750", slug="r750")
switch_type, _ = DeviceType.objects.get_or_create(manufacturer=cisco, model="C9300", slug="c9300")
server, _ = DeviceRole.objects.get_or_create(name="Server", slug="server")
switch, _ = DeviceRole.objects.get_or_create(name="Switch", slug="switch")
debian, _ = Platform.objects.get_or_create(name="Debian 13", slug="debian-13")
tenant, _ = Tenant.objects.get_or_create(name="Internal IT", slug="internal-it")
kind, _ = ClusterType.objects.get_or_create(name="Proxmox", slug="proxmox")
for city in ("Berlin", "Bonn"):
    site, new = Site.objects.get_or_create(name=city, slug=city.lower())
    if not new:
        continue
    house = Location.objects.create(name="House A", slug="a", site=site)
    room = Location.objects.create(name="Server room", slug="sr", site=site, parent=house)
    rack = Rack.objects.create(name="R1", site=site, location=room)
    cluster = Cluster.objects.create(name=f"{city} production", type=kind, scope=site)
    for n in range(1, 11):
        Device.objects.create(
            name=f"{city.lower()}-host-{n:02}",
            device_type=server_type,
            role=server,
            site=site,
            location=room,
            rack=rack,
            position=n * 2,
            face="front",
            serial=f"{city[:3].upper()}{n:04}",
            asset_tag=f"NB-{city[:3].upper()}-{n:04}",
            platform=debian,
            tenant=tenant,
            cluster=cluster,
        )
    for n in range(1, 4):
        Device.objects.create(
            name=f"{city.lower()}-sw-{n:02}", device_type=switch_type, role=switch, site=site, location=room
        )
    for n in range(1, 61):
        VirtualMachine.objects.create(
            name=f"{city.lower()}-vm-{n:03}", cluster=cluster, platform=debian, role=server
        )
print(Device.objects.count(), "devices,", VirtualMachine.objects.count(), "virtual machines")
