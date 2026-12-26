"""Kopexa's reasons in words."""

from django.utils.translation import gettext_lazy as _

REASONS = {
    "UPSERT_REJECTION_INTERNAL_ID_IN_USE": _(
        "Inventory number {number} is already used by another asset in Kopexa."
    ),
    "UPSERT_REJECTION_KIND_CHANGED": _(
        "The asset has a different type in Kopexa. Asset types can't be changed."
    ),
    "UPSERT_REJECTION_STATUS_NOT_ALLOWED": _("This status change is not allowed in Kopexa."),
    "UPSERT_REJECTION_DUPLICATE_KEY": _("The object was sent twice in the same sync."),
    "UPSERT_REJECTION_INVALID": _("Invalid value for {field}."),
}


NUMBER_IN_USE = "UPSERT_REJECTION_INTERNAL_ID_IN_USE"


def reason(row, obj) -> str:
    """``obj`` is NetBox's object, or None if the person may not see it."""
    if not row.rejection:
        return ""
    text = REASONS.get(row.rejection, _("Rejected by Kopexa ({code})."))
    number = getattr(obj, "asset_tag", None) or ""
    if row.rejection == NUMBER_IN_USE and not number:
        return str(_("This inventory number is already used by another asset in Kopexa."))
    return str(text).format(number=number, field=row.field, code=row.rejection)
