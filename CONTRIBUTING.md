# Contributing

You need Docker and [uv](https://docs.astral.sh/uv/).

```bash
docker compose -f dev/compose.yaml up -d --build   # NetBox on http://localhost:8010, admin / admin
dev/manage.sh shell < dev/seed.py                  # example data
dev/manage.sh test netbox_kopexa --keepdb          # the tests, in seconds
dev/test.sh v4.5-4.0.2                             # the tests on another NetBox
uvx ruff check && uvx ruff format --check
python scripts/messages.py                         # after a change to a text
```

- To sync with another Kopexa, put `KOPEXA_API_URL`, `KOPEXA_APP_URL` and
  `KOPEXA_CA_BUNDLE` in `dev/local.env`.
- A bug fix starts with a failing test. The tests use a stand-in for Kopexa and no network.
- Every text needs its German translation in `locale/de`. If NetBox translates the same
  English text itself, NetBox's translation wins, so choose another one.
- `dev/manage.sh makemigrations netbox_kopexa` depends on the newest migrations of your
  NetBox. Lower them by hand to those of the oldest NetBox the plugin supports.
- Commits and pull request titles follow
  [Conventional Commits](https://www.conventionalcommits.org).

## Releases

Release Please keeps a pull request open with the next version and the changelog. Merging
it sets the tag, which is the version, and publishes to PyPI.
