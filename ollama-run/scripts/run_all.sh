#!/bin/bash
# Runs every ticket through Aider + local Ollama: one first attempt, then up to two
# rounds where the checker and test output is given back to the model.
L="$(cd "$(dirname "$0")" && pwd)"
W="$1"
cd "$W" || exit 1
SRC=src/dependency_intelligence
RESULTS="$L/results.txt"
: >"$RESULTS"

check() { # file, pytest args...
  local f="$1"; shift
  uv run ruff format "$f" >/dev/null 2>&1
  {
    echo "mypy:"; uv run mypy "$f" 2>&1 | tail -12
    echo; echo "ruff:"; uv run ruff check "$f" --output-format concise 2>&1 | tail -12
    echo; echo "pytest:"; uv run pytest -q -x --tb=short "$@" 2>&1 | tail -30
  } >"$L/check.txt"
  uv run mypy "$f" >/dev/null 2>&1 && uv run ruff check "$f" >/dev/null 2>&1 && uv run pytest -q "$@" >/dev/null 2>&1
}

ticket() { # id, file, prompt-file, reads (space separated), pytest args...
  local id="$1" f="$2" p="$3" reads="$4"; shift 4
  local round=1
  bash "$L/run_ticket.sh" "$W" "$id-r1" "$p" "$f" $reads >/dev/null
  while true; do
    if check "$f" "$@"; then
      echo "$id: PASS after $round round(s)" >>"$RESULTS"; break
    fi
    echo "$id round $round: $(grep -c 'error' "$L/check.txt") checker error lines; $(tail -1 "$L/check.txt")" >>"$RESULTS"
    if [ "$round" -ge 3 ]; then echo "$id: STILL FAILING after 3 rounds" >>"$RESULTS"; break; fi
    round=$((round + 1))
    { echo "Your last version of this file still fails the checks below. Fix exactly these problems and change nothing else. Use only names that exist in the Python standard library and in the files you were shown."; echo; cat "$L/check.txt"; } >"$L/$id-r$round.prompt"
    bash "$L/run_ticket.sh" "$W" "$id-r$round" "$L/$id-r$round.prompt" "$f" $reads >/dev/null
  done
  cp "$L/check.txt" "$L/$id.final-check.txt"
}

ticket t4 $SRC/cache.py "$L/t4.prompt" "" tests/test_contract.py -k cache_expires
ticket t1 $SRC/sources/pypi.py "$L/t1.prompt" "$SRC/upstream_models.py $SRC/http.py" tests/test_supplied.py
ticket t2 $SRC/sources/osv.py "$L/t2.prompt" "$SRC/upstream_models.py $SRC/advisories.py $SRC/http.py" tests/test_supplied.py
ticket t3 $SRC/sources/deps_dev.py "$L/t3.prompt" "$SRC/upstream_models.py $SRC/http.py" tests/test_contract.py -k "source_adapters or deps_dev_requests"
ticket t5 $SRC/service.py "$L/t5.prompt" "$SRC/singleflight.py $SRC/domain.py $SRC/errors.py" tests/test_contract.py
echo "--- full gate" >>"$RESULTS"
uv run ruff check . 2>&1 | tail -1 >>"$RESULTS"
uv run mypy src tests checks 2>&1 | tail -1 >>"$RESULTS"
uv run pytest -q 2>&1 | tail -1 >>"$RESULTS"
echo DONE >>"$RESULTS"
