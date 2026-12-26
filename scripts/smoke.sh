#!/usr/bin/env bash
# Clean install with a disposable systemd user unit. No OLX traffic.
set -euo pipefail
unset UV_PROJECT_ENVIRONMENT VIRTUAL_ENV PYTHONPATH
export UV_LINK_MODE=copy
cd "$(dirname "$0")/.."
root="$(mktemp -d)"
unit="taberna-test-$$.service"
cleanup() {
  systemctl --user stop "$unit" 2>/dev/null || true
  rm -rf -- "$root"
}
trap cleanup EXIT
cp -r taberna tests pyproject.toml uv.lock scripts *.md "$root/"
cd "$root"
export TABERNA_HOME="$root/store" TABERNA_FIXTURE="$root/offers.json"
uv sync --locked --no-dev --no-install-project --python 3.13 --offline
uv build --offline --no-sources
uv pip install --offline --no-deps dist/*.whl
uv pip check --offline
# Force the CLI and the MCP subprocess to use the installed wheel.
mv taberna source-tree
.venv/bin/python -c 'import taberna; assert "site-packages" in taberna.__file__'
bin="$root/.venv/bin"
"$bin/python" -c 'import json; from tests.sample import sample; print(json.dumps(sample()))' >"$TABERNA_FIXTURE"
"$bin/python" -m unittest tests.test_search.Search.test_stdio tests.test_acceptance
"$bin/taberna" plan '{"config":{"goal":"ОЗУ","queries":["жедел жад"]}}' >/dev/null
"$bin/taberna" watch '{"plan_id":1,"action":"start"}' >/dev/null
scripts/service.sh >"$root/$unit"
systemd-analyze --user verify "$root/$unit"
systemd-run --user --unit="$unit" --setenv=TABERNA_HOME="$TABERNA_HOME" --setenv=TABERNA_FIXTURE="$TABERNA_FIXTURE" "$bin/taberna" worker
for i in {1..10}; do
  if "$bin/taberna" events '{"plan_id":1}' | grep -q summary; then break; fi
  sleep 1
done
"$bin/taberna" events '{"plan_id":1}' | grep summary
systemctl --user is-active "$unit"
systemctl --user stop "$unit"
if systemctl --user is-active --quiet "$unit"; then exit 1; fi
"$bin/taberna" doctor
"$bin/taberna" export >"$root/export.json"
"$bin/taberna" backup "$root/save.sqlite"
"$bin/taberna" restore "$root/save.sqlite"
"$bin/taberna" export | cmp - "$root/export.json"
