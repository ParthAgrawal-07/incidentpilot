#!/usr/bin/env bash
# Checks a one-VM deploy with several API processes (`make deploy-up APIS=2`, ADR-0056): each copy
# gets requests, and while one of them is killed every request is still answered.
set -euo pipefail

API=${API:-http://127.0.0.1:8800}
COMPOSE=(docker compose -f compose.yaml -f compose.deploy.yaml -f compose.balanced.yaml)
mapfile -t copies < <("${COMPOSE[@]}" ps -q api)
[ "${#copies[@]}" -ge 2 ] || { echo "only ${#copies[@]} API process is running"; exit 1; }

served() { # container: how often it has served the run page, by its own count (probes do not count)
  docker exec "$1" python -c '
import re, urllib.request
text = urllib.request.urlopen("http://127.0.0.1:8800/metrics", timeout=5).read().decode()
name = "incidentpilot_http_request_duration_seconds_count"
print(int(sum(float(n) for n in re.findall(name + r"\{.*\"/ui\".*\} (\S+)", text))))'
}
ask() { # path: 80 requests, eight at a time, all of which must be answered
  seq 80 | xargs -P 8 -I{} curl -fsS --max-time 10 -o /dev/null "$API$1"
}

before=()
for copy in "${copies[@]}"; do before+=("$(served "$copy")"); done
ask /ui
for i in "${!copies[@]}"; do
  got=$(($(served "${copies[$i]}") - before[i]))
  [ "$got" -ge 1 ] || { echo "API process $((i + 1)) got no request"; exit 1; }
  echo "API process $((i + 1)) answered $got of 80"
done

trap 'docker start "${copies[0]}" >/dev/null' EXIT
docker kill "${copies[0]}" >/dev/null
ask /readyz # reads Postgres and Redis
echo "with one API process killed, the rest answered 80 of 80"
