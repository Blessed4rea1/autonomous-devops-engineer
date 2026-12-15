"""Tiny inventory service used to demo the agent.

Exposes /healthz for probes and /metrics in Prometheus format.
"""
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STOCK = {"widget": 12, "gadget": 0}
_lock = threading.Lock()
REQUESTS = {}  # (path_kind, status) -> count


def available(item: str) -> bool:
    return STOCK.get(item, 0) > 0


def metrics_text() -> str:
    lines = ["# HELP app_http_requests_total HTTP requests served",
             "# TYPE app_http_requests_total counter"]
    with _lock:
        for (kind, status), n in sorted(REQUESTS.items()):
            lines.append(f'app_http_requests_total{{handler="{kind}",status="{status}"}} {n}')
    return "\n".join(lines) + "\n"


class Handler(BaseHTTPRequestHandler):
    def _send(self, status, body, ctype="application/json", kind="item"):
        with _lock:
            REQUESTS[(kind, status)] = REQUESTS.get((kind, status), 0) + 1
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/healthz":
            return self._send(200, '{"status": "ok"}', kind="health")
        if self.path == "/metrics":
            return self._send(200, metrics_text(), "text/plain; version=0.0.4", kind="metrics")
        item = self.path.strip("/")
        return self._send(200, json.dumps({"item": item, "available": available(item)}))

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    port = int(os.getenv("PORT", "8000"))  # port = 8000
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
