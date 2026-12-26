from os import environ

PLUGINS = ["netbox_kopexa"]
PLUGINS_CONFIG = {
    "netbox_kopexa": {
        name: environ[variable]
        for name, variable in {
            "api_url": "KOPEXA_API_URL",
            "app_url": "KOPEXA_APP_URL",
            "ca_bundle": "KOPEXA_CA_BUNDLE",
        }.items()
        if variable in environ
    }
}
