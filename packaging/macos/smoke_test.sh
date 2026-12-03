#!/usr/bin/env bash
# Test the built "U1 Farm.app" the way a person uses it: opened through
# Launch Services (as Finder does), opened again while it runs (it must open
# the dashboard again, not do nothing), then quit from the dashboard.
# Usage: packaging/macos/smoke_test.sh <path to U1 Farm.app>
set -euo pipefail

app="$1"
data="$(mktemp -d)"
log="$data/u1farm.log"
port=8433
url="http://127.0.0.1:$port"

show_log() { echo "--- u1farm.log"; cat "$log" 2> /dev/null || true; }
trap show_log ERR

launch() {
  # BROWSER=true: "open the dashboard" runs /usr/bin/true instead of a browser
  open --env BROWSER=true "$app" --args --port "$port" --data-dir "$data"
}

wait_for() {  # wait_for <seconds> <command...>
  local seconds=$1
  shift
  for _ in $(seq 1 "$seconds"); do "$@" && return 0; sleep 1; done
  "$@"
}

answers() { curl -sf -o /dev/null "$url/api/info"; }
handed_over() { grep -q "already running" "$log"; }
stopped() { ! curl -sf -o /dev/null "$url/api/info"; }

echo "== First launch"
launch
wait_for 60 answers
info=$(curl -sf "$url/api/info")
grep -q '"can_quit":true' <<< "$info"
page=$(curl -sf "$url/")
grep -q "<title>U1 Farm" <<< "$page"
curl -sf -o /dev/null "$url/js/main.js"

echo "== Second launch while running"
launch
wait_for 30 handed_over
answers

echo "== Quit"
reply=$(curl -sf -X POST "$url/api/quit")
grep -q '"stopping":true' <<< "$reply"
wait_for 30 stopped
grep -q "quit from the dashboard" "$log"

echo "== Opens again after quitting"
launch
wait_for 60 answers
curl -sf -o /dev/null -X POST "$url/api/quit"
wait_for 30 stopped

show_log
echo "smoke test passed"
