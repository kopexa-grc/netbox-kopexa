"""From a NetBox object to the record Kopexa gets. Reads objects, never the database."""

from collections.abc import Callable

SITE = "dcim.site"
LOCATION = "dcim.location"
DEVICE = "dcim.device"
CLUSTER = "virtualization.cluster"
VM = "virtualization.virtualmachine"
TYPES = (SITE, LOCATION, DEVICE, CLUSTER, VM)
"""In the order they are sent: what others depend on comes first."""

GROUP, GROUP_ID = "kopexa.group", "main"
"""The main group of a space. It stands for no object of NetBox."""

KINDS = {
    SITE: "PHYSICAL",
    LOCATION: "PHYSICAL",
    DEVICE: "HARDWARE",
    CLUSTER: "GROUP",
    VM: "VIRTUAL_MACHINE",
}
LED = ("internalId", "serial", "manufacturer", "model", "os", "location", "externalUrl")
"""Fields NetBox leads besides the name. The others belong to people in Kopexa."""

MAX = 255
MAX_URL = 2048


def external_id(pk: int, created) -> str:
    """Primary key and creation time: after a restore NetBox gives old keys to new
    objects, and those must not take over the asset of another one."""
    return f"{pk}-{int(created.timestamp())}" if created else str(pk)


def _cut(text: str, limit: int = MAX) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _link(url: str) -> dict:
    """Kopexa refuses the whole record for a link it does not take."""
    return {"externalUrl": url} if url.startswith(("https://", "http://")) and len(url) <= MAX_URL else {}


def _device_name(device) -> str:
    if device.name:
        return device.name
    mark = device.asset_tag or device.serial or f"#{device.pk}"
    return f"{device.device_type.manufacturer.name} {device.device_type.model} ({mark})"


def _place(site, location, path: Callable[[int], str], rack=None, position=None) -> str:
    parts = [site.name] if site else []
    if location:
        parts.append(path(location))
    text = " / ".join(parts)
    if rack:
        text += f" / {rack.name}"
        if position is not None:
            text += f", U{float(position):g}"
    return text


def _about(obj, type_: str, url: str) -> str:
    """The description of a new asset. People maintain it from then on."""
    lines = []
    if obj.description:
        lines += [_plain(obj.description), ""]
    role = getattr(obj, "role", None)
    tenant = getattr(obj, "tenant", None)
    if role:
        lines.append(f"- Role: {_plain(role.name)}")
    if type_ == CLUSTER:
        lines.append(f"- Type: {_plain(obj.type.name)}")
    if tenant:
        lines.append(f"- Tenant: {_plain(tenant.name)}")
    lines.append(f"- [NetBox]({url})" if url else "- From NetBox")
    return "\n".join(lines)


def _plain(text: str) -> str:
    """NetBox's text is no Markdown; Kopexa's description is."""
    text = " ".join(str(text).split())
    return "".join("\\" + c if c in "\\`*_[]<>#|!" else c for c in text)


def record(obj, type_: str, *, path: Callable[[int], str], url: str = "") -> dict:
    """What Kopexa gets, without ``kind``. Empty values are left out."""
    values = {"displayName": obj.name}
    if type_ == LOCATION:
        values["location"] = _place(obj.site, obj.parent_id, path)
    elif type_ == CLUSTER:
        values["location"] = _place(obj._site, obj._location_id, path)
    elif type_ == VM:
        values["serial"] = obj.serial
        values["os"] = obj.platform.name if obj.platform else ""
        # NetBox copies the cluster's site to the VM.
        values["location"] = _place(obj.site, None, path)
    elif type_ == DEVICE:
        values |= {
            "displayName": _device_name(obj),
            "internalId": obj.asset_tag,
            "serial": obj.serial,
            "manufacturer": obj.device_type.manufacturer.name,
            "model": obj.device_type.model,
            "os": obj.platform.name if obj.platform else "",
            "location": _place(obj.site, obj.location_id, path, obj.rack, obj.position),
        }
    if not str(values["displayName"] or "").strip():
        values["displayName"] = f"#{obj.pk}"
    return {
        "externalType": type_,
        "externalId": external_id(obj.pk, obj.created),
        **{field: _cut(value) for field, value in values.items() if value and str(value).strip()},
        **_link(url),
        "onCreate": {"description": _about(obj, type_, url)},
    }


def group(name: str, url: str) -> dict:
    """The asset everything else hangs below."""
    source = f"[NetBox]({url})" if url else "NetBox"
    return {
        "externalType": GROUP,
        "externalId": GROUP_ID,
        "kind": "GROUP",
        "displayName": _cut(name),
        **_link(url),
        "onCreate": {"description": f"Everything that comes from {source}."},
    }


def with_cleared(new: dict, sent: list[str]) -> dict:
    """Empties what NetBox had sent before and no longer has. A value it never sent
    stays as it is: somebody may have typed it in Kopexa."""
    return new | {field: "" for field in LED if field in sent and field not in new}
