#!/usr/bin/env bash
# Runs every check of the three parts, side by side, and says which failed and how many tests were skipped.
# A failed check never stops the others. The commands are the ones under "Commands" in CLAUDE.md.
cd "$(dirname "$0")/.." || exit 1
logs=$(mktemp -d)
trap 'rm -rf "$logs"' EXIT
names=()

check() { # check <name> <folder> <command...>
  local name=$1 folder=$2
  shift 2
  names+=("$name")
  (cd "$folder" && "$@") >"$logs/$name" 2>&1 &
  echo $! >"$logs/$name.pid"
}

if [ -f .env.test ]; then
  check pytest . uv run --env-file .env.test pytest -q -rs
else # never the real database: without the test database, its tests are skipped
  check pytest . env -u DATABASE_URL -u READER_DATABASE_URL -u ADMIN_DATABASE_URL uv run pytest -q -rs
fi
check mypy . uv run mypy app tests
check ruff . uv run ruff check app tests
check unused . scripts/unused.sh
check api-tests api npm test
check api-types api npm run typecheck
check web-build web npm run build
check web-lint web npm run lint
check web-browser web npm run test:e2e

failed=0 skipped=0
for name in "${names[@]}"; do
  if wait "$(cat "$logs/$name.pid")"; then result=ok; else result=FAILED failed=$((failed + 1)); fi
  # The last "<n> skipped" of a test run is its number of tests (Vitest prints one for the files first).
  count=$(grep -oE '[0-9]+ skipped' "$logs/$name" | tail -1 | grep -oE '[0-9]+' || true)
  skipped=$((skipped + ${count:-0}))
  printf '%-12s %s%s\n' "$name" "$result" "${count:+, $count skipped}"
  [ "$result" = ok ] || tail -40 "$logs/$name"
done
[ -f .env.test ] || echo "No .env.test here, so the database tests were skipped. README.md, \"Test database\", says how to make it."
echo "Failed checks: $failed. Skipped tests: $skipped."
[ "$failed" -eq 0 ]
