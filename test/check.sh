#!/usr/bin/env bash
# What the Octavia controller needs from a fresh amphora: the agent answers on 9443, over TLS,
# to the holder of a client certificate and to nobody else.
set -euo pipefail

fail() {
  echo "::error::$*"
  guest 'systemctl status amphora-agent certs-ramfs --no-pager; sudo tail -n 60 /var/log/amphora-agent.log /var/log/syslog' || true
  exit 1
}
api() {  # api <path> [curl options]
  curl -sS --noproxy amphora --max-time 20 --cacert "$WORK_DIR/ca.pem" --connect-to amphora:9443:127.0.0.1:9443 \
    "https://amphora:9443$1" "${@:2}"
}
cert=(--cert "$WORK_DIR/controller.pem" --key "$WORK_DIR/controller.key")

deadline=$(( SECONDS + 300 ))
until version=$(api / "${cert[@]}" 2>"$WORK_DIR/curl.err") && jq -e .api_version <<< "$version" >/dev/null 2>&1; do
  (( SECONDS < deadline )) || fail "the amphora agent does not answer on port 9443: $(cat "$WORK_DIR/curl.err") $version"
  sleep 3
done
echo "agent: $version"

info=$(api /1.0/info "${cert[@]}") || fail "GET /1.0/info failed"
echo "info: $info"
jq -e '.hostname == "oic-boot-test"' <<< "$info" >/dev/null || fail "hostname not taken from the metadata"
jq -e '.haproxy_version | test("^[0-9]+\\.")' <<< "$info" >/dev/null || fail "no HAProxy version reported"

if api / >/dev/null 2>&1; then
  fail "the agent answers without a client certificate"
fi
echo "client certificate required"

python3 "$(dirname "$0")/controller.py" || fail "the load balancer test failed"

guest 'mountpoint -q /var/lib/octavia/certs' || fail "no encrypted ramfs for the certificates"
guest 'haproxy -v | head -n 1' || fail "haproxy does not run"
