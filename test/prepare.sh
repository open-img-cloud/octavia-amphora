#!/usr/bin/env bash
# Files the Octavia controller injects into an amphora: the agent configuration, the server
# certificate of the agent and the CA that signs the controller's client certificate.
set -euo pipefail

cd "$WORK_DIR"
openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj /CN=oic-test-ca \
  -addext keyUsage=critical,keyCertSign,cRLSign \
  -keyout ca.key -out ca.pem 2>/dev/null
issue() {  # issue <name>
  openssl req -newkey rsa:2048 -nodes -subj "/CN=$1" -keyout "$1.key" -out "$1.csr" 2>/dev/null
  openssl x509 -req -in "$1.csr" -CA ca.pem -CAkey ca.key -CAcreateserial -days 2 \
    -extfile <(printf 'subjectAltName=DNS:%s\n' "$1") -out "$1.pem" 2>/dev/null
}
issue amphora
issue controller

mkdir -p "$FILES_DIR/etc/octavia/certs"
cat amphora.pem amphora.key > "$FILES_DIR/etc/octavia/certs/server.pem"
cp ca.pem "$FILES_DIR/etc/octavia/certs/client_ca.pem"

# Same sections as octavia/amphorae/backends/agent/templates/amphora_agent_conf.template,
# with Octavia's default values.
cat > "$FILES_DIR/etc/octavia/amphora-agent.conf" <<CONF
[DEFAULT]
debug = False
use_syslog = True
syslog_log_facility = LOG_LOCAL1

[haproxy_amphora]
base_cert_dir = /var/lib/octavia/certs
base_path = /var/lib/octavia
bind_host = 0.0.0.0
bind_port = 9443
haproxy_cmd = /usr/sbin/haproxy
user_log_facility = 0
administrative_log_facility = 1

[health_manager]
controller_ip_port_list = 169.254.169.1:5555
heartbeat_interval = 3
heartbeat_key = oic-boot-test

[amphora_agent]
agent_server_ca = /etc/octavia/certs/client_ca.pem
agent_server_cert = /etc/octavia/certs/server.pem
agent_request_read_timeout = 180
amphora_id = 00000000-0000-0000-0000-000000000001
amphora_udp_driver = keepalived_lvs
agent_tls_protocol = TLSv1.2

[controller_worker]
loadbalancer_topology = SINGLE
CONF
