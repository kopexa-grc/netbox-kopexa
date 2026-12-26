from dcim.models import DeviceRole, Site
from django import forms
from django.utils.translation import gettext_lazy as _
from extras.models import Tag
from tenancy.models import Tenant
from utilities.forms.fields import DynamicModelMultipleChoiceField
from utilities.forms.rendering import FieldSet

from .models import Connection, Target
from .scope import FILTERS, MODELS

STATUSES = (
    ("", _("Don't change")),
    ("DRAFT", _("Draft")),
    ("ACTIVE", _("Active")),
    ("ACTION_REQUIRED", _("Action required")),
    ("OUT_OF_ORDER", _("Out of order")),
    ("DISPOSED", _("Disposed")),
)
SUGGESTED = {
    "active": "ACTIVE",
    "offline": "OUT_OF_ORDER",
    "paused": "OUT_OF_ORDER",
    "failed": "ACTION_REQUIRED",
    "decommissioning": "ACTION_REQUIRED",
    "retired": "DISPOSED",
}


class ManualForm(forms.Form):
    app_id = forms.RegexField(r"^\d{1,20}$", label=_("App ID"), help_text=_("Digits only"))
    installation_id = forms.RegexField(r"^[A-Za-z0-9_-]{1,100}$", label=_("Installation ID"))


class InstallationForm(forms.Form):
    installation_id = forms.RegexField(r"^[A-Za-z0-9_-]{1,100}$", label=_("New installation ID"))


class SpacesForm(forms.Form):
    spaces = forms.MultipleChoiceField(widget=forms.CheckboxSelectMultiple, label=_("Spaces"))

    def __init__(self, *args, spaces, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["spaces"].choices = [(space["name"], space["title"]) for space in spaces]


class SettingsForm(forms.ModelForm):
    fieldsets = (
        FieldSet("report_created", "report_changed", "report_deleted", name=_("Sync immediately")),
        FieldSet("interval", name=_("Full sync")),
    )

    class Meta:
        model = Connection
        fields = ("report_created", "report_changed", "report_deleted", "interval")
        help_texts = {
            "report_created": _("Synced within about a minute. If disabled, with the next full sync."),
            "report_changed": _("Synced within about a minute. If disabled, with the next full sync."),
            "report_deleted": _("Synced within about a minute. If disabled, with the next full sync."),
            "interval": _("Compares all objects and fixes any differences."),
        }


class StatusForm(forms.ModelForm):
    """One choice per status NetBox knows, also those from FIELD_CHOICES."""

    class Meta:
        model = Connection
        fields = ("dispose_deleted",)
        help_texts = {
            "dispose_deleted": _(
                "If disabled, deleted objects keep their status in Kopexa. Assets are never deleted."
            ),
        }

    def __init__(self, *args, suggest=False, **kwargs):
        super().__init__(*args, **kwargs)
        chosen = SUGGESTED if suggest else self.instance.statuses
        found: dict[str, tuple[str, list[str]]] = {}
        for model in MODELS.values():
            for value, label in model._meta.get_field("status").flatchoices:
                found.setdefault(value, (label, []))[1].append(str(model._meta.verbose_name_plural))
        for value, (label, models) in found.items():
            text = ", ".join(models)
            if value == "planned":
                text += ". " + _("With “Don't change”, new planned devices and VMs are not synced.")
            self.fields[f"status_{value}"] = forms.ChoiceField(
                choices=STATUSES,
                required=False,
                label=label,
                help_text=text,
                initial=chosen.get(value, ""),
            )
        self.order_fields([name for name in self.fields if name != "dispose_deleted"])

    def save(self, commit=True):
        self.instance.statuses = {
            name.removeprefix("status_"): value
            for name, value in self.cleaned_data.items()
            if name.startswith("status_") and value
        }
        self.instance.save(update_fields=["statuses", "dispose_deleted"])
        return self.instance


class TargetForm(forms.ModelForm):
    roles = DynamicModelMultipleChoiceField(
        DeviceRole.objects.all(),
        required=False,
        label=_("Only these roles"),
        help_text=_("Used with “By role”. Includes child roles."),
    )
    excluded_roles = DynamicModelMultipleChoiceField(
        DeviceRole.objects.all(),
        required=False,
        label=_("Exclude roles"),
        help_text=_("Used with “Everything” and “By tag”."),
    )
    tags = DynamicModelMultipleChoiceField(
        Tag.objects.all(),
        required=False,
        label=_("Tags"),
        help_text=_("Used with “By tag”. Objects need at least one of these tags."),
    )
    tenants = DynamicModelMultipleChoiceField(
        Tenant.objects.all(), required=False, label=_("Tenants"), help_text=_("Leave empty for all")
    )
    sites = DynamicModelMultipleChoiceField(
        Site.objects.all(), required=False, label=_("Sites"), help_text=_("Leave empty for all")
    )

    class Meta:
        model = Target
        fields = ("mode", "roles", "excluded_roles", "tags", "tenants", "sites", "group")
        widgets = {"group": forms.TextInput(attrs={"placeholder": "NetBox"})}
        help_texts = {
            "group": _(
                "Groups all synced assets under one parent asset with this name. Leave empty for no group."
            )
        }

    def clean(self):
        data = super().clean()
        for mode, field in ((Target.Mode.ROLE, "roles"), (Target.Mode.TAG, "tags")):
            if data.get("mode") == mode and not data.get(field):
                self.add_error(field, _("Select at least one."))
        return data

    def save(self, commit=True):
        # Only what the chosen mode uses counts, or a hidden field would still filter.
        mode = self.cleaned_data["mode"]
        if mode != Target.Mode.ROLE:
            self.cleaned_data["roles"] = DeviceRole.objects.none()
        if mode != Target.Mode.TAG:
            self.cleaned_data["tags"] = Tag.objects.none()
        if mode == Target.Mode.ROLE:
            self.cleaned_data["excluded_roles"] = DeviceRole.objects.none()
        self.instance.restricted = [name for name in FILTERS if self.cleaned_data[name]]
        return super().save(commit)


class KindsForm(forms.Form):
    """One choice per device role. Roles nobody uses are left out."""

    def __init__(self, *args, target, kinds, **kwargs):
        super().__init__(*args, **kwargs)
        self.target = target
        choices = [("", _("Hardware (default)"))] + [
            (kind["slug"], kind.get("displayName") or kind["slug"])
            for kind in kinds
            if kind["slug"] != "HARDWARE"
        ]
        offered = {slug for slug, _name in choices}
        for role in DeviceRole.objects.filter(devices__isnull=False).distinct():
            chosen = target.kinds.get(str(role.pk), "")
            extra = [(chosen, chosen)] if chosen not in offered else []
            self.fields[f"role_{role.pk}"] = forms.ChoiceField(
                choices=choices + extra, required=False, label=role.name, initial=chosen
            )

    def save(self):
        kinds = dict(self.target.kinds)
        for name, value in self.cleaned_data.items():
            role = name.removeprefix("role_")
            if value:
                kinds[role] = value
            else:
                kinds.pop(role, None)
        self.target.kinds = kinds
        self.target.save(update_fields=["kinds"])
