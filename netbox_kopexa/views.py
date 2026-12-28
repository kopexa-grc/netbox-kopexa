import json

import kopexa
from django.contrib import messages
from django.contrib.auth.mixins import AccessMixin
from django.db.models import Count, Q
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.views.generic import View
from utilities.paginator import EnhancedPaginator, get_paginate_count

from . import __version__, client, connect, crypto, links, mapping, messages_for
from .forms import InstallationForm, KindsForm, ManualForm, SettingsForm, SpacesForm, StatusForm, TargetForm
from .jobs import SyncJob, queue
from .models import Connection, PendingChange, SyncRecord, Target
from .scope import MODELS, select

OVERVIEW = "plugins:netbox_kopexa:overview"
CONNECTION = "plugins:netbox_kopexa:settings_connection"
SPACES = "plugins:netbox_kopexa:settings_spaces"
TILES = {
    SyncRecord.State.SYNCED: "",
    SyncRecord.State.REJECTED: "danger",
    SyncRecord.State.OUT: "",
    SyncRecord.State.GONE: "warning",
}


def page(request, name, **context):
    return render(request, f"netbox_kopexa/{name}.html", {"links": links, **context})


def summary(connection) -> list[dict]:
    """The spaces and how many objects are in which state."""
    rows = {target.pk: {"target": target} for target in connection.targets.all()}
    counts = (
        SyncRecord.objects.filter(target__in=rows)
        .order_by()
        .values_list("target", "state")
        .annotate(Count("pk"))
    )
    for pk, state, count in counts:
        rows[pk][state] = count
    return list(rows.values())


class Page(AccessMixin, View):
    """Signed-in people with a permission on the connection. Never open to anonymous
    visitors, also where NetBox itself is."""

    permission = "netbox_kopexa.change_connection"
    need = None
    """Which connection the page needs: None, "any", or a "new" one being set up."""

    def dispatch(self, request, *args, **kwargs):
        user = request.user
        if not user.is_authenticated or not user.has_perm(self.permission):
            return self.handle_no_permission()
        self.connection = connect.current()
        if self.need == "any" and not self.connection:
            return redirect(OVERVIEW)
        if self.need == "new" and (not self.connection or self.connection.status != "new"):
            return redirect(OVERVIEW)
        return super().dispatch(request, *args, **kwargs)

    def setup_confirmed(self, request) -> bool:
        """A connection being set up belongs to the session that Kopexa confirmed."""
        if self.connection.status != Connection.Status.NEW or connect.confirmed(request, self.connection):
            return True
        if self.connection.app_id and self.connection.installation_id:
            messages.info(request, _("Your setup session has expired. Open Kopexa again to continue."))
        return False


class Overview(Page):
    permission = "netbox_kopexa.view_connection"

    def get(self, request):
        connection = self.connection
        targets = summary(connection) if connection else []
        return page(
            request,
            "overview",
            connection=connection,
            targets=targets,
            tiles=[
                (state.label, sum(row.get(state.value, 0) for row in targets), state.value, color)
                for state, color in TILES.items()
            ],
            enabled=client.may_send(),
            isolated=client.isolated(),
            problem=client.PROBLEMS.get(connection.problem) if connection else None,
            manage_link=connect.manage_link(connection)
            if connection and connection.problem in ("permission", "space", "login")
            else None,
            jobs=SyncJob.get_jobs().order_by("-created")[:5],
            may_change=request.user.has_perm("netbox_kopexa.change_connection"),
        )


class Connect(Page):
    """Start of the setup, and the place to go on with it."""

    def get(self, request):
        connection = self.connection
        if connection and connection.status == Connection.Status.ACTIVE:
            return redirect(OVERVIEW)
        link = manifest = None
        if connection:
            try:
                link = connect.link(request, connection)
                manifest = connect.manifest(request, connection)
            except (kopexa.KopexaError, crypto.Unreadable) as error:
                messages.error(request, client.explain(error))
        return page(
            request,
            "connect",
            connection=connection,
            link=link,
            manifest=manifest,
            public_key=json.dumps(connection.public_key, indent=2) if connection else "",
            confirmed=bool(connection) and connect.confirmed(request, connection),
            form=ManualForm(
                initial={
                    "app_id": connection.app_id or connection.records_app_id,
                    "installation_id": connection.installation_id,
                }
                if connection
                else None
            ),
        )

    def post(self, request):
        try:
            connect.begin(request)
        except kopexa.KopexaError as error:
            messages.error(request, f"{client.explain(error)} ({error})")
        return redirect("plugins:netbox_kopexa:connect")


class Registered(Page):
    need = "new"

    def get(self, request):
        try:
            link = connect.registered(request, self.connection)
            return HttpResponseRedirect(link) if link else redirect("plugins:netbox_kopexa:spaces")
        except kopexa.InvalidInputError:
            messages.error(
                request, _("This link doesn't match a setup started in this browser. Please start again.")
            )
        except (kopexa.KopexaError, crypto.Unreadable) as error:
            messages.error(request, client.explain(error))
        return redirect("plugins:netbox_kopexa:connect")


class Installed(Page):
    def get(self, request):
        if not self.connection:
            return redirect(OVERVIEW)
        if self.connection.status != Connection.Status.NEW:
            # Somebody changed the installation in Kopexa. Nothing of the address is
            # taken over; new spaces wait for a person to choose them.
            return redirect("plugins:netbox_kopexa:spaces")
        try:
            link = connect.installed(request, self.connection)
        except Exception as error:
            # Never back to Kopexa from here: that could go on forever.
            messages.error(request, self.explain(error))
            response = redirect("plugins:netbox_kopexa:connect")
        else:
            response = HttpResponseRedirect(link) if link else redirect("plugins:netbox_kopexa:spaces")
        response["Referrer-Policy"] = "no-referrer"
        return response

    def explain(self, error):
        if isinstance(error, kopexa.InvalidInputError):
            return _("This link doesn't match a setup started in this browser. Please try again.")
        if isinstance(error, kopexa.SetupRefusedError):
            return _("Kopexa couldn't confirm the setup. The link may have expired. Please try again.")
        if isinstance(error, kopexa.SetupUnavailableError):
            return _("Kopexa can't confirm the setup right now. Please try again in a few minutes.")
        return client.explain(error)


class Install(Page):
    """To Kopexa, to install the app or to confirm who is asking."""

    need = "new"

    def get(self, request):
        if not self.connection.app_id:
            return redirect("plugins:netbox_kopexa:connect")
        try:
            return HttpResponseRedirect(client.setup(request, self.connection).start())
        except (kopexa.KopexaError, crypto.Unreadable) as error:
            messages.error(request, client.explain(error))
            return redirect("plugins:netbox_kopexa:connect")


class Manual(Page):
    """A person types the two IDs. A link never fills them in."""

    need = "new"

    def post(self, request):
        form = ManualForm(request.POST)
        if not form.is_valid():
            messages.error(request, _("Enter the app ID and installation ID from Kopexa."))
            return redirect("plugins:netbox_kopexa:connect")
        self.connection.app_id = form.cleaned_data["app_id"]
        self.connection.installation_id = form.cleaned_data["installation_id"]
        self.connection.save(update_fields=["app_id", "installation_id"])
        connect.confirm(request, self.connection)
        return redirect("plugins:netbox_kopexa:spaces")


class Spaces(Page):
    """The confirmation, and later the choice of other spaces."""

    need = "any"

    def load(self, request):
        if not self.setup_confirmed(request):
            return None
        try:
            return connect.spaces(self.connection)
        except Exception as error:
            messages.error(request, client.explain(error))
            return None

    def back(self):
        active = self.connection.status == Connection.Status.ACTIVE
        return redirect(SPACES if active else "plugins:netbox_kopexa:connect")

    def get(self, request):
        if (spaces := self.load(request)) is None:
            return self.back()
        chosen = list(self.connection.targets.values_list("space", flat=True))
        form = SpacesForm(spaces=spaces, initial={"spaces": chosen})
        return self.show(request, form, spaces)

    def show(self, request, form, spaces):
        return page(
            request,
            "spaces",
            connection=self.connection,
            form=form,
            empty=not spaces,
            manage_link=connect.manage_link(self.connection),
        )

    def post(self, request):
        if (spaces := self.load(request)) is None:
            return self.back()
        form = SpacesForm(request.POST, spaces=spaces)
        if not form.is_valid():
            return self.show(request, form, spaces)
        new = connect.set_targets(
            self.connection, [s for s in spaces if s["name"] in form.cleaned_data["spaces"]]
        )
        if self.connection.status == Connection.Status.ACTIVE:
            if new:
                messages.info(request, _("Select what to sync to the new space, then start the sync."))
            return redirect(new[0] if len(new) == 1 else SPACES)
        return redirect(OVERVIEW)


class Start(Page):
    """From here on the inventory goes to Kopexa."""

    need = "new"

    def post(self, request):
        if not self.setup_confirmed(request) or not self.connection.targets.exists():
            return redirect("plugins:netbox_kopexa:connect")
        connect.start(self.connection)
        queue()
        messages.success(request, _("First sync started."))
        return redirect(OVERVIEW)


class StartTarget(Page):
    """The same for a space that was added later."""

    need = "any"

    def post(self, request, pk):
        target = get_object_or_404(Target, pk=pk)
        if self.connection.status != Connection.Status.ACTIVE:
            return redirect(OVERVIEW)
        Target.objects.filter(pk=pk).update(started=True)
        PendingChange.request_full()
        queue()
        messages.success(request, _("First sync to {space} started.").format(space=target))
        return redirect(OVERVIEW)


class SyncNow(Page):
    need = "any"

    def post(self, request):
        Connection.objects.filter(pk=self.connection.pk).update(paused_until=None)
        PendingChange.request_full()
        queue()
        messages.success(request, _("Full sync started."))
        return redirect(OVERVIEW)


class Disconnect(Page):
    """Forgets key, settings and records. The assets stay in Kopexa."""

    need = "any"

    def get(self, request):
        return page(request, "disconnect", connection=self.connection)

    def post(self, request):
        self.connection.delete()
        PendingChange.objects.all().delete()
        messages.success(request, _("Disconnected. Your assets are still in Kopexa."))
        return redirect(OVERVIEW)


class Settings(Page):
    need = "any"

    def get(self, request):
        return page(request, "settings", tab="general", form=SettingsForm(instance=self.connection))

    def post(self, request):
        form = SettingsForm(request.POST, instance=self.connection)
        if not form.is_valid():
            return page(request, "settings", tab="general", form=form)
        # Only its own fields: a sync may be writing to the same row.
        self.connection.save(update_fields=list(form.Meta.fields))
        messages.success(request, _("Settings saved."))
        return redirect("plugins:netbox_kopexa:settings")


class SettingsStatus(Page):
    need = "any"

    def get(self, request):
        form = StatusForm(instance=self.connection, suggest="suggest" in request.GET)
        return page(request, "settings_status", tab="status", form=form)

    def post(self, request):
        form = StatusForm(request.POST, instance=self.connection)
        if not form.is_valid():
            return page(request, "settings_status", tab="status", form=form)
        form.save()
        if self.connection.status == Connection.Status.ACTIVE:
            PendingChange.request_full()
            queue()
        messages.success(request, _("Settings saved."))
        return redirect("plugins:netbox_kopexa:settings_status")


class SettingsSpaces(Page):
    need = "any"

    def get(self, request):
        return page(
            request,
            "settings_spaces",
            tab="spaces",
            connection=self.connection,
            targets=summary(self.connection),
            manage_link=connect.manage_link(self.connection),
        )


class Reconnect(Page):
    """For a lost or revoked key: a new one, with the settings as they are."""

    need = "any"

    def post(self, request):
        try:
            connect.begin(request, again=True)
        except kopexa.KopexaError as error:
            messages.error(request, client.explain(error))
            return redirect(CONNECTION)
        return redirect("plugins:netbox_kopexa:connect")


class Reinstalled(Page):
    """The app was removed from the organization and installed again."""

    need = "any"

    def post(self, request):
        form = InstallationForm(request.POST)
        if not form.is_valid():
            messages.error(request, _("Enter the installation ID from Kopexa."))
            return redirect(CONNECTION)
        try:
            connect.reinstalled(self.connection, form.cleaned_data["installation_id"])
        except Exception as error:
            messages.error(request, client.explain(error))
            return redirect(CONNECTION)
        connect.confirm(request, self.connection)
        if self.connection.status == Connection.Status.ACTIVE:
            queue()
        messages.success(request, _("Saved. Check your spaces."))
        return redirect("plugins:netbox_kopexa:spaces")


class SettingsConnection(Page):
    """What is connected to what, for the person who looks for a failure."""

    need = "any"

    def get(self, request):
        try:
            fingerprint = client.load_key(self.connection).fingerprint
        except (kopexa.KopexaError, crypto.Unreadable) as error:
            fingerprint = None
            messages.error(request, client.explain(error))
        names = ("enabled", "api_url", "app_url", "ca_bundle", "private_key_file")
        return page(
            request,
            "settings_connection",
            tab="connection",
            connection=self.connection,
            fingerprint=fingerprint,
            form=InstallationForm(),
            manage_link=connect.manage_link(self.connection),
            configuration=[(name, client.setting(name)) for name in names],
            version=__version__,
        )

    def post(self, request):
        """Tries the connection. Sends nothing of the inventory."""
        try:
            spaces = connect.spaces(self.connection)
        except Exception as error:
            messages.error(request, client.explain(error))
        else:
            if self.connection.status == Connection.Status.ACTIVE and self.connection.problem:
                # It works again. Do not wait for the next attempt.
                Connection.objects.filter(pk=self.connection.pk).update(paused_until=None)
                PendingChange.request_full()
                queue()
            names = ", ".join(space["title"] for space in spaces) or "-"
            messages.success(request, _("Connection works. Available spaces: {spaces}").format(spaces=names))
        return redirect(CONNECTION)


class TargetEdit(Page):
    need = "any"

    def get(self, request, pk):
        target = get_object_or_404(Target, pk=pk)
        return self.show(request, target, TargetForm(instance=target))

    def show(self, request, target, form):
        count = select(target).count()
        preview = [(MODELS[type_]._meta.verbose_name_plural, count[type_]) for type_ in mapping.TYPES]
        return page(request, "target", target=target, form=form, preview=preview)

    def post(self, request, pk):
        target = get_object_or_404(Target, pk=pk)
        form = TargetForm(request.POST, instance=target)
        if not form.is_valid():
            return self.show(request, get_object_or_404(Target, pk=pk), form)
        form.save()
        PendingChange.request_full()
        messages.success(request, _("Saved. Applies from the next sync."))
        return redirect(target)


class Kinds(Page):
    need = "any"

    def form(self, request, target, data=None):
        try:
            with client.connect(self.connection, timeout=(5, 15), max_wait=5, max_attempts=2) as api:
                kinds = api.asset_kinds.list(target.space)
        except Exception as error:
            messages.error(request, client.explain(error))
            return None
        return KindsForm(data, target=target, kinds=kinds)

    def get(self, request, pk):
        target = get_object_or_404(Target, pk=pk)
        if (form := self.form(request, target)) is None:
            return redirect(target)
        return page(request, "kinds", target=target, form=form)

    def post(self, request, pk):
        target = get_object_or_404(Target, pk=pk)
        if (form := self.form(request, target, request.POST)) is None:
            return redirect(target)
        if not form.is_valid():
            return page(request, "kinds", target=target, form=form)
        form.save()
        messages.success(request, _("Saved. Applies to new assets."))
        return redirect(target)


class ReleaseBrake(Page):
    need = "any"

    def post(self, request, pk):
        target = get_object_or_404(Target, pk=pk)
        # The number the person saw. If more is gone by now, the brake holds again.
        seen = request.POST.get("count", "")
        if target.held_back and seen == str(target.held_back):
            Target.objects.filter(pk=pk, held_back=target.held_back).update(release_brake=True)
            PendingChange.request_full()
            queue()
            messages.success(request, _("The deleted objects will be marked as disposed."))
        else:
            messages.warning(request, _("The number of deleted objects has changed. Please check again."))
        return redirect(OVERVIEW)


class Records(Page):
    permission = "netbox_kopexa.view_connection"

    def get(self, request):
        rows = SyncRecord.objects.select_related("target").exclude(state="disposed")
        state = request.GET.get("state", "")
        if state in SyncRecord.State.values:
            rows = SyncRecord.objects.select_related("target").filter(state=state)
        if (type_ := request.GET.get("type", "")) in MODELS:
            rows = rows.filter(type=type_)
        search = request.GET.get("q", "").strip()
        if search and request.user.is_superuser:
            rows = rows.filter(label__icontains=search)
        elif search:
            # A hit would tell the name of an object the person may not see.
            allowed = Q(type=mapping.GROUP)
            for name, model in MODELS.items():
                visible = model.objects.restrict(request.user, "view").values("pk")
                allowed |= Q(type=name, object_id__in=visible)
            rows = rows.filter(allowed, label__icontains=search)
        paginator = EnhancedPaginator(rows, get_paginate_count(request))
        found = paginator.get_page(request.GET.get("page"))
        for row in found:
            grouping = row.type == mapping.GROUP
            row.type_name = _("Main group") if grouping else MODELS[row.type]._meta.verbose_name
        visible = {
            type_: {
                obj.pk: obj
                for obj in model.objects.restrict(request.user, "view").filter(
                    pk__in=[row.object_id for row in found if row.type == type_]
                )
            }
            for type_, model in MODELS.items()
        }
        for row in found:
            row.object = visible.get(row.type, {}).get(row.object_id)
            row.reason = messages_for.reason(row, row.object)
            # Whoever may not see an object in NetBox does not see its name here.
            if row.object is None and row.type != mapping.GROUP and not request.user.is_superuser:
                row.label = _("Hidden")
        return page(
            request,
            "records",
            page=found,
            paginator=paginator,
            state=state,
            states=SyncRecord.State,
            type=type_,
            types=[(name, model._meta.verbose_name_plural) for name, model in MODELS.items()],
            search=search,
        )
