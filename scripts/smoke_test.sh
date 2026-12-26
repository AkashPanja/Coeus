#!/usr/bin/env bash
# Quick check of a running Coeus: health, login, addresses of automations.
#   scripts/smoke_test.sh http://localhost:8765 [address-token]
set -u
BASE="${1:-http://localhost:8765}"
TOKEN="${2:-}"
pass=0; fail=0
check() { # name expected actual
  if [ "$2" = "$3" ]; then echo "PASS  $1"; pass=$((pass+1)); else echo "FAIL  $1 (expected $2, got $3)"; fail=$((fail+1)); fi
}
code() { curl -s -o /dev/null -w '%{http_code}' "$@"; }

check "health"                             200 "$(code "$BASE/healthz")"
check "login or first-run page"            200 "$(code -L "$BASE/login")"
check "wall needs a login"                 303 "$(code "$BASE/")"
check "API needs a login"                  401 "$(code "$BASE/api/status")"
check "automations reject a wrong address" 404 "$(code -X POST "$BASE/api/hooks/not-the-address")"
if [ -n "$TOKEN" ]; then
  echo "--- one automation (waits until it has looked) ---"
  curl -s -X POST "$BASE/api/hooks/$TOKEN"; echo
fi
echo "$pass passed, $fail failed"
[ "$fail" -eq 0 ]
