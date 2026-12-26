#!/bin/sh
# Runs manage.py in the development NetBox: dev/manage.sh test netbox_kopexa --keepdb
cd "$(dirname "$0")" && exec docker compose run --rm -T --user "$(id -u):0" --entrypoint /opt/netbox/venv/bin/python \
  netbox /opt/netbox/netbox/manage.py "$@"
