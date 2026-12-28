<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/kopexa-grc/netbox-kopexa/main/.github/assets/kopexa-dark.svg">
  <img alt="Kopexa" src="https://raw.githubusercontent.com/kopexa-grc/netbox-kopexa/main/.github/assets/kopexa.svg" height="40">
</picture>

# NetBox plugin for Kopexa

**[Documentation](https://developers.kopexa.com/integrations/netbox/)**

Syncs your [NetBox](https://github.com/netbox-community/netbox) inventory to
[Kopexa](https://kopexa.com): devices, virtual machines, clusters, sites and locations
become assets.

- **One-way sync.** NetBox is the source of truth. The plugin never changes your NetBox data.
- **Flexible selection.** Sync everything, or filter by role, tag, tenant and site, separately
  for each Kopexa space.
- **Near real time.** Changes show up in Kopexa within about a minute. A full sync runs
  every day.
- **Safe deletes.** Objects deleted in NetBox are marked as disposed in Kopexa, never deleted.
  Unusually large deletions need your confirmation.

```mermaid
flowchart LR
  N[NetBox] -- change --> Q[Background job] -- outbound HTTPS --> K[Kopexa]
```

## Install

| Plugin | NetBox | Python |
|---|---|---|
| 0.2, 0.1 | 4.5 to 4.7 | 3.12 or newer |

1. Install the plugin in NetBox's virtual environment:

   ```bash
   pip install netbox-kopexa
   ```

   Add `netbox-kopexa` to `local_requirements.txt`, so that it is kept when you upgrade
   NetBox.

2. Enable it in `configuration.py`:

   ```python
   PLUGINS = ["netbox_kopexa"]
   ```

3. Run the migrations, then restart NetBox and its worker:

   ```bash
   python manage.py migrate
   ```

The sync runs in the background worker (`manage.py rqworker`). For netbox-docker, see
[Using NetBox plugins](https://github.com/netbox-community/netbox-docker/wiki/Using-Netbox-Plugins).

## Connect

1. Open **Kopexa → Overview** and click **Connect to Kopexa**.
2. In Kopexa, review the permissions, register the app and select the spaces it can access.
3. Kopexa takes you back to NetBox and confirms that you manage the app. Select the spaces to
   sync to. After 30 minutes, NetBox asks you to confirm again in Kopexa.
4. On the overview, click **Asset types by role** and check the types. An asset's type can't be
   changed later.
5. Review the selection and start the sync. Nothing is sent before that.

NetBox generates the key pair. The private key never leaves NetBox and is encrypted with
`SECRET_KEY`.

If someone else manages apps in Kopexa, or your NetBox doesn't use HTTPS, use **Manual
setup** on the same page.

## Add spaces or permissions

Access is managed in Kopexa. To sync to another space:

1. Add the space to the app in Kopexa. **Kopexa → Settings → Spaces** has a link.
2. In NetBox, select the space, review the selection and asset types, and start the sync.

If a new plugin version needs additional permissions, the release notes say so. Approve them
on the app's page in Kopexa.

## Troubleshooting

If the plugin loses access, your assets stay in Kopexa and pending changes are kept in NetBox.
**Kopexa → Overview** shows the error, and the plugin retries every hour.

| Problem | Effect | Solution |
|---|---|---|
| Space removed from the app | Other spaces keep syncing | Add the space again. Missed changes are synced automatically |
| Permission revoked | Sync stops | Grant the permission again |
| App uninstalled | Sync stops | Install the same app again and enter the new installation ID under **Settings → Connection** |
| Key revoked | Sync stops | Click **Connect again** under **Settings → Connection** and choose **Connect an existing app** in Kopexa |

Always reconnect the same app. A new app creates duplicates of all assets.

Large deletions are detected per sync. Deleting objects in several small batches does not
trigger the confirmation.

## Synced data

- **Always:** name, asset tag, serial number, manufacturer, model, platform, location,
  dependencies, a link to the object and, if you map it, the status
- **Only when an asset is created:** role, tenant and description
- **Never:** IP addresses, comments, custom fields and configuration

## Dependencies

The plugin also syncs how objects depend on each other. In Kopexa, an asset inherits the
highest protection need of everything that depends on it. For example, a critical virtual
machine makes its host and server room critical too.

```mermaid
flowchart LR
  VM[Virtual machine] --> C[Cluster] --> H[Host] --> L[Location] --> S[Site] -.-> G[Main group]
  VM -->|if set| H
  H -->|in a device bay| CH[Chassis] --> L
```

Arrows point to what an object depends on. If an object in between isn't synced, its
dependencies move up to the next one. Dependencies synced by the plugin are read-only in
Kopexa, but you can add your own to other assets.

**Main group:** To keep the asset list in Kopexa tidy, you can group all synced assets under
one parent asset, such as "NetBox". The group is created as active. Set its name in the selection of a space. If you clear the name,
the group is marked as disposed and the other assets are kept.

## Status mapping

New assets start as drafts. Under **Kopexa → Settings → Status** you choose which Kopexa
status each NetBox status maps to, for example "Offline" to "Out of order". By default, the
status is not synced.

- The status is only updated when it changes in NetBox or when you change the mapping. Until
  then, manual changes in Kopexa are kept.
- Planned devices and VMs are only synced if "Planned" is mapped.
- Assets mapped to "Disposed" keep syncing, but lose their dependencies.

## Settings

Most settings are under **Kopexa → Settings**. The following are optional and set in
`configuration.py`:

```python
PLUGINS_CONFIG = {
    "netbox_kopexa": {
        "private_key_file": "/run/secrets/kopexa.pem",
    }
}
```

| Setting | Default | Meaning |
|---|---|---|
| `enabled` | `True` | Set to `False` to disable the sync, for example in a test instance |
| `private_key_file` | | Read the key from a file instead of the database |
| `ca_bundle` | | CA certificates, for example for a TLS-inspecting proxy |
| `api_url` | `https://api.kopexa.com` | Kopexa API URL |
| `app_url` | `https://app.kopexa.com` | Kopexa app URL |

The plugin uses NetBox's `HTTP_PROXIES` and `PROXY_ROUTERS` settings. If `ISOLATED_DEPLOYMENT`
is set, the sync is disabled.

> [!WARNING]
> A test instance with a copy of your production database syncs to the same Kopexa spaces.
> Set `enabled` to `False` before you start it.

## Permissions

| Permission | Allows |
|---|---|
| `netbox_kopexa.view_connection` | View the sync status and linked assets |
| `netbox_kopexa.change_connection` | Connect, change settings and start syncs |

## Uninstall

Click **Disconnect** under **Settings → Connection**, drop the tables and uninstall the package. Your
assets stay in Kopexa.

```bash
python manage.py migrate netbox_kopexa zero
```

## Help

[Documentation](https://developers.kopexa.com/integrations/netbox/) ·
[Manage apps in Kopexa](https://developers.kopexa.com/apps/installed-apps/)

Bugs and ideas: [issues](https://github.com/kopexa-grc/netbox-kopexa/issues). Security
problems: [SECURITY.md](https://github.com/kopexa-grc/netbox-kopexa/blob/main/SECURITY.md). Contributing: [CONTRIBUTING.md](https://github.com/kopexa-grc/netbox-kopexa/blob/main/CONTRIBUTING.md).

This project is not affiliated with or endorsed by NetBox Labs. License:
[Apache-2.0](https://github.com/kopexa-grc/netbox-kopexa/blob/main/LICENSE).
