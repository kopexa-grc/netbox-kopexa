#!/bin/sh
# Runs the tests on a NetBox of its own, for example: dev/test.sh v4.5-4.0.2
# Leaves nothing behind; what follows the version goes to "manage.py test".
version=${1:?which NetBox image, for example v4.7-5.1.2} && shift
cd "$(dirname "$0")" || exit 1
export NETBOX="$version"
project="netbox-kopexa-test-$(echo "$version" | tr -c 'a-z0-9\n' '-')"
trap 'docker compose -p "$project" -f compose.yaml down --volumes >/dev/null 2>&1' EXIT
run() {
  docker compose -p "$project" -f compose.yaml run --rm -T --user "$(id -u):0" \
    --entrypoint /opt/netbox/venv/bin/python netbox /opt/netbox/netbox/manage.py "$@"
}
docker compose -p "$project" -f compose.yaml build --quiet netbox || exit 1
docker compose -p "$project" -f compose.yaml up --detach --wait postgres redis || exit 1
run test netbox_kopexa "$@"
