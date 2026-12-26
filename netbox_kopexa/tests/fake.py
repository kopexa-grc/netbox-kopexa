"""Stands in for Kopexa, with the rules of its asset API that matter here."""

from types import SimpleNamespace

from kopexa._input import check

DEVICE_KIND = "HARDWARE"


class FakeKopexa:
    def __init__(self, app_id="1"):
        self.app_id = app_id
        self.stored: list[dict] = []
        self.calls: list[list[dict]] = []
        self.refused_statuses: set[str] = set()
        self.fail_on_call: dict[int, Exception] = {}
        self.assets = SimpleNamespace(batch_upsert=self.batch_upsert, list=self.list)

    # --- what a test looks at ---

    def by_type(self, type_):
        return [a for a in self.stored if (a.get("externalKey") or {}).get("type") == type_]

    def named(self, name):
        found = [a for a in self.stored if a["displayName"] == name]
        assert len(found) == 1, f"{len(found)} assets are called {name}"
        return found[0]

    def by_hand(self, **values):
        self.stored.append({"status": "ASSET_STATUS_ACTIVE", **values})
        return self.stored[-1]

    @property
    def sent(self):
        return [record for call in self.calls for record in call]

    # --- the API ---

    def list(self, space, *, source=None, external_type=None, external_id=None, internal_id=None):
        for asset in list(self.stored):
            key = asset.get("externalKey") or {}
            if (
                (source is None or key.get("source") == source)
                and (external_type is None or key.get("type") == external_type)
                and (external_id is None or key.get("id") == external_id)
                and (internal_id is None or asset.get("internalId") == internal_id)
            ):
                yield dict(asset)

    def batch_upsert(self, space, records):
        """Like the SDK: nothing is sent before somebody reads the answers, and it
        refuses fields it does not know."""
        yield from self._send([check("UpsertAsset", r, allow_unknown=False) for r in records])

    def _send(self, records):
        records = [dict(record) for record in records]
        assert 0 < len(records) <= 200
        self.calls.append(records)
        if error := self.fail_on_call.pop(len(self.calls), None):
            raise error
        results = [{"record": record, **self._upsert(record)} for record in records]
        for record, result in zip(records, results, strict=True):
            if "parents" in record and "asset" in result:
                result["skippedParents"] = self._link(record)
        return results

    def _find(self, type_, id_):
        key = {"source": f"apps/{self.app_id}", "type": type_, "id": id_}
        return next((a for a in self.stored if a.get("externalKey") == key), None)

    def _link(self, record):
        """Replaces the links to assets of this app, never others."""
        keys = record["parents"]["keys"]
        assert len(keys) <= 200
        asset = self._find(record["externalType"], record["externalId"])
        source = f"apps/{self.app_id}"
        kept = [p for p in asset.get("parents", []) if (p.get("externalKey") or {}).get("source") != source]
        found = [(key, self._find(key["externalType"], key["externalId"])) for key in keys]
        asset["parents"] = kept + [{"externalKey": parent["externalKey"]} for _, parent in found if parent]
        return [
            {"key": key, "reason": "SKIPPED_PARENT_REASON_NOT_FOUND"} for key, parent in found if not parent
        ]

    def parents(self, name):
        """The names of what an asset hangs below."""
        keys = [p["externalKey"] for p in self.named(name).get("parents", [])]
        return sorted(a["displayName"] for a in self.stored if a.get("externalKey") in keys)

    def _upsert(self, record):
        def reject(code, field=""):
            return {
                "outcome": "UPSERT_OUTCOME_REJECTED",
                "rejection": f"UPSERT_REJECTION_{code}",
                "field": field,
            }

        if record.get("externalUrl") and not record["externalUrl"].startswith(("https://", "http://")):
            return reject("INVALID", "external_url")
        if record.get("status") in self.refused_statuses:
            return reject("STATUS_NOT_ALLOWED", "status")
        key = {
            "source": f"apps/{self.app_id}",
            "type": record["externalType"],
            "id": record["externalId"],
        }
        asset = next((a for a in self.stored if a.get("externalKey") == key), None)
        number = record.get("internalId")
        holder = next((a for a in self.stored if number and a.get("internalId") == number), None)
        outcome = "UPDATED"
        if holder and holder is not asset:
            if asset or holder.get("externalKey") or holder["kind"] != record["kind"]:
                return reject("INTERNAL_ID_IN_USE", "internal_id")
            asset, outcome = holder, "TAKEN_OVER"
            asset["externalKey"] = key
        if asset is None:
            if not record.get("displayName"):
                return reject("INVALID", "display_name")
            asset, outcome = {"externalKey": key, "status": "ASSET_STATUS_DRAFT"}, "CREATED"
            asset |= {"kind": record["kind"], **record.get("onCreate", {})}
            self.stored.append(asset)
        if asset["kind"] != record["kind"]:
            return reject("KIND_CHANGED", "kind")
        before = dict(asset)
        if record.get("status") == "ASSET_STATUS_DRAFT" and asset["status"] == "ASSET_STATUS_ACTIVE":
            record = {k: v for k, v in record.items() if k != "status"}
        asset |= {
            k: v
            for k, v in record.items()
            if k not in ("externalType", "externalId", "onCreate", "kind", "parents")
        }
        if outcome == "UPDATED" and before == asset:
            outcome = "UNCHANGED"
        return {"outcome": f"UPSERT_OUTCOME_{outcome}", "asset": dict(asset)}
