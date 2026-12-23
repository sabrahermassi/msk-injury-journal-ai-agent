#!/usr/bin/env bash
# Fails on code that nothing uses. Code only a test uses counts as unused, so tests are left out (knip: --production).
cd "$(dirname "$0")/.." || exit 1
part=${1:-all} failed=0

if [[ "$part" != ts ]]; then
  # Ignored names: forget_verdicts is for the tests, and only_its_own_keys is a Pydantic validator.
  found=$(uvx --no-build vulture@2.16 app scripts --min-confidence 60 --ignore-names "forget_verdicts,only_its_own_keys" \
    --ignore-decorators "@router.*,@app.*,@field_validator,@model_validator")
  status=$?
  # 0: nothing found. 3: something found. Anything else: vulture itself failed.
  [[ "$status" -eq 0 || "$status" -eq 3 ]] || exit "$status"
  # Variables and attributes are left out: here they are Pydantic and dataclass fields, and Ruff finds unused locals.
  if grep -vE "unused (variable|attribute)" <<<"$found" | grep .; then failed=1; fi
fi

if [[ "$part" != python ]]; then
  for folder in api web; do # --production leaves the tests out, and the run without it checks them
    for mode in "" --production; do
      (cd "$folder" && npx --yes --ignore-scripts knip@6.58.0 --no-config-hints $mode) || failed=1
    done
  done
fi

exit "$failed"
