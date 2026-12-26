#!/usr/bin/env bash
# Build sdist -> wheel, install in isolation, and verify CLI/MCP without OLX traffic.
# Options: --offline (use local uv cache only), --systemd (test user unit), --python VER.
set -euo pipefail

offline=0
with_systemd=0
python_version=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --offline)
      offline=1
      shift
      ;;
    --systemd)
      with_systemd=1
      shift
      ;;
    --python)
      [[ $# -ge 2 ]] || { echo "Missing value for --python" >&2; exit 2; }
      python_version="$2"
      shift 2
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 2
      ;;
  esac
done

unset UV_PROJECT_ENVIRONMENT VIRTUAL_ENV PYTHONPATH
export UV_LINK_MODE=copy

repo="$(cd "$(dirname "$0")/.." && pwd)"
root="$(mktemp -d)"
unit="taberna-test-$$.service"

cleanup() {
  if [[ "$with_systemd" -eq 1 ]]; then
    systemctl --user stop "$unit" 2>/dev/null || true
  fi
  rm -rf -- "$root"
}
trap cleanup EXIT

uv_flags=()
if [[ "$offline" -eq 1 ]]; then
  uv_flags+=(--offline)
fi
py_flags=()
if [[ -n "$python_version" ]]; then
  py_flags+=(--python "$python_version")
fi

# Verify that the source distribution is self-contained.
cd "$repo"
uv build --sdist --no-sources "${uv_flags[@]}" --out-dir "$root/sdist"
sdist="$(echo "$root"/sdist/*.tar.gz)"
tar -xzf "$sdist" -C "$root"
pkg_dir="$(find "$root" -mindepth 1 -maxdepth 1 -type d ! -name sdist)"
cd "$pkg_dir"

export TABERNA_HOME="$root/store" TABERNA_FIXTURE="$root/offers.json"
uv sync --locked --no-dev --no-install-project "${uv_flags[@]}" "${py_flags[@]}"
uv build --wheel --no-sources "${uv_flags[@]}" --out-dir "$pkg_dir/dist"
uv pip install "${uv_flags[@]}" --no-deps "$pkg_dir"/dist/*.whl
uv pip check "${uv_flags[@]}"

# Ensure both CLI and MCP subprocesses import the installed wheel, not src/.
mv src source-tree
bin="$pkg_dir/.venv/bin"
"$bin/python" -c 'import taberna; assert "site-packages" in taberna.__file__, taberna.__file__'
"$bin/python" -c 'import json; from tests.sample import sample; print(json.dumps(sample()))' >"$TABERNA_FIXTURE"
"$bin/python" -m unittest \
  tests.test_contract.ContractTest.test_cli_and_mcp_version_match_project \
  tests.test_search.Search.test_stdio tests.test_acceptance
"$bin/taberna" plan '{"config":{"goal":"ОЗУ","queries":["жедел жад"]}}' >/dev/null
"$bin/taberna" watch '{"plan_id":1,"action":"start"}' >/dev/null

if [[ "$with_systemd" -eq 1 ]]; then
  scripts/service.sh >"$root/$unit"
  systemd-analyze --user verify "$root/$unit"
  systemd-run --user --unit="$unit" \
    --setenv=TABERNA_HOME="$TABERNA_HOME" \
    --setenv=TABERNA_FIXTURE="$TABERNA_FIXTURE" \
    "$bin/taberna" worker
  for _ in {1..10}; do
    if "$bin/taberna" events '{"plan_id":1}' | grep -q summary; then
      break
    fi
    sleep 1
  done
  "$bin/taberna" events '{"plan_id":1}' | grep summary
  systemctl --user is-active "$unit"
  systemctl --user stop "$unit"
  if systemctl --user is-active --quiet "$unit"; then
    exit 1
  fi
else
  "$bin/taberna" worker once >/dev/null
  "$bin/taberna" events '{"plan_id":1}' | grep summary
fi

"$bin/taberna" doctor
"$bin/taberna" export >"$root/export.json"
"$bin/taberna" backup "$root/save.sqlite"
"$bin/taberna" restore "$root/save.sqlite"
"$bin/taberna" export | cmp - "$root/export.json"
