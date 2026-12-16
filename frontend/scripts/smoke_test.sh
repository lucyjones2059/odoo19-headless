#!/usr/bin/env bash
# Smoke test: 9090 frontend (no -d) + 8069 backend with web/static absent.
# Prereqs: both services running (see plan.md §10). Login admin/123.
set -u
BASE="${BASE:-http://localhost:9090}"
CJ="${CJ:-/tmp/opencode/smoke_cookies.txt}"
PASS=0; FAIL=0
check() { if [ "$2" = "$3" ]; then echo "PASS $1 ($2)"; PASS=$((PASS+1)); else echo "FAIL $1: got [$2] want [$3]"; FAIL=$((FAIL+1)); fi; }

rm -f "$CJ"
check "health" "$(curl -s -o /dev/null -w '%{http_code}' $BASE/health)" 200
check "favicon(local)" "$(curl -s -o /dev/null -w '%{http_code}' $BASE/web/static/img/favicon.ico)" 200

LOGIN=$(curl -c "$CJ" -s $BASE/web/login)
CSRF=$(printf "%s" "$LOGIN" | grep -o 'csrf_token" value="[^"]*"' | sed 's/.*value="\([^"]*\)".*/\1/')
check "login page csrf" "$([ -n "$CSRF" ] && echo yes)" yes

CODE=$(curl -b "$CJ" -c "$CJ" -s -o /dev/null -w '%{http_code}' -X POST $BASE/web/login \
  --data-urlencode "db=odoo19_backend" --data-urlencode "login=admin" \
  --data-urlencode "password=123" --data-urlencode "csrf_token=$CSRF")
check "login POST" "$CODE" 303

HTML=$(curl -b "$CJ" -s -w '\n%{http_code}' $BASE/odoo)
check "odoo html" "$(printf "%s" "$HTML" | tail -1)" 200
CSS=$(printf "%s" "$HTML" | grep -o '/web/assets/[^"]*web.assets_web.min.css' | head -1)
JS=$(printf "%s" "$HTML" | grep -o '/web/assets/[^"]*web.assets_web.min.js' | head -1)
check "css bundle" "$(curl -b "$CJ" -s -o /dev/null -w '%{http_code}' "$BASE$CSS")" 200
check "js bundle" "$(curl -b "$CJ" -s -o /dev/null -w '%{http_code}' "$BASE$JS")" 200
check "lazy bundle json" "$(curl -b "$CJ" -s -o /dev/null -w '%{http_code}' "$BASE/web/bundle/web.assets_backend_lazy?lang=en_US")" 200
check "menus" "$(curl -b "$CJ" -s -o /dev/null -w '%{http_code}' "$BASE/web/webclient/load_menus")" 200

RESP=$(curl -b "$CJ" -s -X POST $BASE/web/dataset/call_kw/res.users/search_read \
  -H "Content-Type: application/json" \
  -d '{"jsonrpc":"2.0","method":"call","params":{"model":"res.users","method":"search_read","args":[],"kwargs":{"fields":["name","login"],"limit":3}},"id":1}')
case "$RESP" in *"Administrator"*) check "search_read" ok ok;; *) check "search_read" "$RESP" ok;; esac

check "db manager blocked" "$(curl -s -o /dev/null -w '%{http_code}' $BASE/web/database/selector)" 403

echo "---"
echo "PASS=$PASS FAIL=$FAIL"
[ "$FAIL" = 0 ]
