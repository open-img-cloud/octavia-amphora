"""Prints the HAProxy configuration of a load balancer, rendered by Octavia itself.

Runs in the amphora: the agent's virtualenv holds the whole octavia package, hence the templates
the controller of the same series uses. The load balancer is described on stdin, as JSON.
"""
import json
import sys

from octavia.common import config  # noqa: F401  registers the options the templates read
from octavia.common.jinja.haproxy.combined_listeners import jinja_cfg


class Model:
    """A database object of Octavia: a field that is not given is None."""

    def __init__(self, **fields):
        self.__dict__.update(fields)

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return None


lb = json.load(sys.stdin, object_hook=lambda d: Model(**d) if d else {})
for listener in lb.listeners:
    listener.load_balancer = lb
    listener.default_pool = listener.pools[0]
print(jinja_cfg.JinjaTemplater().build_config(
    host_amphora=lb.amphorae[0], listeners=lb.listeners, tls_certs={},
    haproxy_versions=sys.argv[1].split(".")[:2], amp_details={}))
