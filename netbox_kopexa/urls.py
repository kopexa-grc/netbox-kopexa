from django.urls import path
from django.views.generic import RedirectView

from . import views

urlpatterns = [
    path("", RedirectView.as_view(pattern_name="plugins:netbox_kopexa:overview")),
    path("overview/", views.Overview.as_view(), name="overview"),
    path("connect/", views.Connect.as_view(), name="connect"),
    path("connect/registered/", views.Registered.as_view(), name="registered"),
    path("connect/install/", views.Install.as_view(), name="install"),
    path("connect/installed/", views.Installed.as_view(), name="installed"),
    path("connect/manual/", views.Manual.as_view(), name="manual"),
    path("connect/spaces/", views.Spaces.as_view(), name="spaces"),
    path("disconnect/", views.Disconnect.as_view(), name="disconnect"),
    path("settings/", views.Settings.as_view(), name="settings"),
    path("settings/status/", views.SettingsStatus.as_view(), name="settings_status"),
    path("settings/spaces/", views.SettingsSpaces.as_view(), name="settings_spaces"),
    path("settings/connection/", views.SettingsConnection.as_view(), name="settings_connection"),
    path("connect/again/", views.Reconnect.as_view(), name="reconnect"),
    path("connect/reinstalled/", views.Reinstalled.as_view(), name="reinstalled"),
    path("start/", views.Start.as_view(), name="start"),
    path("sync/", views.SyncNow.as_view(), name="sync"),
    path("assets/", views.Records.as_view(), name="records"),
    path("spaces/<int:pk>/", views.TargetEdit.as_view(), name="target"),
    path("spaces/<int:pk>/kinds/", views.Kinds.as_view(), name="kinds"),
    path("spaces/<int:pk>/start/", views.StartTarget.as_view(), name="start_target"),
    path("spaces/<int:pk>/dispose/", views.ReleaseBrake.as_view(), name="release"),
]
