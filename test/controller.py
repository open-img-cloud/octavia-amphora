#!/usr/bin/env python3
"""Stands in for the Octavia controller: creates a load balancer on the amphora and uses it.

It makes the calls Octavia's worker makes (plug the VIP, upload certificates and configuration,
start, delete) and listens to the heartbeats like Octavia's health manager. Two web servers on
the runner are the members. Standard library only; it ends with the test.
"""
import hashlib
import hmac
import http.client
import http.server
import json
import os
import pathlib
import socket
import ssl
import subprocess
import threading
import time
import zlib

WORK = pathlib.Path(os.environ["WORK_DIR"])
HERE = pathlib.Path(__file__).parent
KEY = b"oic-boot-test"      # heartbeat_key of prepare.sh
LB, AMP = "00000000-0000-0000-0000-00000000001b", "00000000-0000-0000-0000-000000000001"
HTTP, HTTPS = "00000000-0000-0000-0000-000000000080", "00000000-0000-0000-0000-000000000443"
POOL = "00000000-0000-0000-0000-00000000000a"
MEMBERS = {"00000000-0000-0000-0000-0000000000a1": 8101, "00000000-0000-0000-0000-0000000000a2": 8102}
# The network of the VIP. QEMU answers at .2 for the runner: the members are there.
VIP, VRRP_IP, NET, RUNNER, MAC = "10.77.0.10", "10.77.0.11", "10.77.0.0/24", "10.77.0.2", "fa:16:3e:00:00:10"
FORWARDS = {80: 8080, 443: 8443}

heartbeats = []


def wait(seconds, what, check):
    deadline = time.monotonic() + seconds
    while True:
        try:
            result = check()
        except ssl.SSLCertVerificationError:
            raise
        except (OSError, http.client.HTTPException) as err:
            result, what_failed = None, f" ({err})"
        else:
            what_failed = ""
        if result:
            return result
        if time.monotonic() > deadline:
            raise SystemExit(f"::error::{what}{what_failed}")
        time.sleep(1)


def agent(method, path, body=None, expect=(200, 202)):
    ctx = ssl.create_default_context(cafile=WORK / "ca.pem")
    ctx.load_cert_chain(WORK / "controller.pem", WORK / "controller.key")
    ctx.check_hostname = False      # reached through 127.0.0.1; the CA is checked
    if isinstance(body, dict):
        body = json.dumps(body)
    conn = http.client.HTTPSConnection("127.0.0.1", 9443, context=ctx, timeout=90)
    conn.request(method, "/1.0/" + path, body, {"Content-Type": "application/json"} if body else {})
    answer = conn.getresponse()
    text = answer.read().decode()
    if answer.status not in expect:
        raise SystemExit(f"::error::{method} {path}: HTTP {answer.status} {text}")
    return json.loads(text) if text else None


def listen_heartbeats():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", 5555))
    while True:
        data = sock.recv(65535)
        payload, signature = data[:-64], data[-64:]
        if hmac.compare_digest(hmac.new(KEY, payload, hashlib.sha256).hexdigest().encode(), signature):
            heartbeats.append(json.loads(zlib.decompress(payload)))


def member(port):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = str(port).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def request(port):
    """One request through the VIP: the port of the member that answered, or None."""
    if port == 443:
        ctx = ssl.create_default_context(cafile=WORK / "ca.pem")
        ctx.check_hostname = False
        conn = http.client.HTTPSConnection("127.0.0.1", FORWARDS[port], context=ctx, timeout=10)
    else:
        conn = http.client.HTTPConnection("127.0.0.1", FORWARDS[port], timeout=10)
    conn.request("GET", "/")
    answer = conn.getresponse()
    body = answer.read().decode()
    return int(body) if answer.status == 200 else None


def member_status(member_id):
    """Status of a member in the last heartbeat, None before the first one about it."""
    for pool in (heartbeats[-1]["pools"] if heartbeats else {}).values():
        return pool["members"].get(member_id)


def main():
    threading.Thread(target=listen_heartbeats, daemon=True).start()
    servers = {port: member(port) for port in MEMBERS.values()}
    wait(60, "no signed heartbeat from the amphora", lambda: heartbeats)
    print("signed heartbeat received")

    # Nova plugs the port of the VIP in the running amphora, then Octavia configures it.
    subprocess.run(["monitor", f"netdev_add user,id=vip,net={NET},host={RUNNER}"], check=True)
    for guest, host in FORWARDS.items():
        subprocess.run(["monitor", f"hostfwd_add vip tcp:127.0.0.1:{host}-{VIP}:{guest}"], check=True)
    subprocess.run(["monitor", f"device_add virtio-net-pci,netdev=vip,mac={MAC}"], check=True)
    vip = {"subnet_cidr": NET, "gateway": RUNNER, "mac_address": MAC, "vrrp_ip": VRRP_IP,
           "mtu": 1500, "host_routes": [], "additional_vips": []}
    wait(60, "the network card of the VIP does not show up",
         lambda: "message" in agent("POST", f"plug/vip/{VIP}", vip, expect=(202, 404)))
    print(f"VIP {VIP} plugged")

    certificate = (WORK / "amphora.pem").read_text() + (WORK / "amphora.key").read_text()
    certs = f"/var/lib/octavia/certs/{LB}"
    agent("PUT", f"loadbalancer/{LB}/certificates/web.pem", certificate)
    agent("PUT", f"loadbalancer/{LB}/certificates/{HTTPS}.pem", f"{certs}/web.pem\n")

    status = {"enabled": True, "provisioning_status": "ACTIVE", "operating_status": "ONLINE"}
    pool = {"id": POOL, "protocol": "HTTP", "lb_algorithm": "ROUND_ROBIN", "tls_enabled": False, **status,
            "members": [{"id": i, "ip_address": RUNNER, "protocol_port": p, "weight": 1, "backup": False, **status}
                        for i, p in MEMBERS.items()],
            "health_monitor": {"id": POOL, "type": "HTTP", "delay": 2, "timeout": 2, "fall_threshold": 2,
                               "rise_threshold": 2, "http_method": "GET", "url_path": "/",
                               "expected_codes": "200", "http_version": 1.0, **status}}
    common = {"insert_headers": {}, "l7policies": [], "connection_limit": -1, "peer_port": 1025,
              "pools": [pool], **status}
    lb = {"id": LB, "project_id": "oic", "topology": "SINGLE", "enabled": True,
          "vip": {"ip_address": VIP}, "additional_vips": [],
          "amphorae": [{"id": AMP, "status": "ALLOCATED", "role": "STANDALONE", "vrrp_ip": VRRP_IP, "ha_ip": VIP}],
          "listeners": [{"id": HTTP, "protocol": "HTTP", "protocol_port": 80, **common},
                        {"id": HTTPS, "protocol": "TERMINATED_HTTPS", "protocol_port": 443,
                         "tls_certificate_id": "web", "tls_versions": ["TLSv1.2", "TLSv1.3"], **common}]}
    version = agent("GET", "info")["haproxy_version"]
    script = (HERE / "render.py").read_text()
    subprocess.run(["guest", "cat > /tmp/render.py"], input=script, text=True, check=True)
    config = subprocess.run(["guest", f"/opt/amphora-agent-venv/bin/python3 -W ignore /tmp/render.py {version}"],
                            input=json.dumps(lb), text=True, check=True, stdout=subprocess.PIPE).stdout
    agent("PUT", f"loadbalancer/{AMP}/{LB}/haproxy", config)
    agent("PUT", f"loadbalancer/{LB}/start")
    print("load balancer configured and started")

    for port in FORWARDS:
        wait(90, f"port {port} of the VIP does not reach both members",
             lambda: {request(port) for _ in range(4)} == set(MEMBERS.values()))
        print(f"port {port}: traffic balanced between the two members")

    (lost, lost_port), (kept, kept_port) = MEMBERS.items()
    wait(60, "the heartbeats do not report the members up",
         lambda: member_status(lost) == member_status(kept) == "UP")
    servers[lost_port].shutdown()
    servers[lost_port].server_close()
    wait(60, "the heartbeats do not report the stopped member down",
         lambda: member_status(lost) == "DOWN" and member_status(kept) == "UP")
    if {request(80) for _ in range(6)} != {kept_port}:
        raise SystemExit("::error::requests are lost after a member stops")
    print("stopped member reported down, traffic goes to the other one")

    agent("DELETE", f"listeners/{LB}")
    print("load balancer deleted")


if __name__ == "__main__":
    main()
