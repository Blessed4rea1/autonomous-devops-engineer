import os
import sys
import threading
import urllib.request
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from app import Handler, available  # noqa: E402


def test_available():
    assert available("widget") and not available("gadget") and not available("nope")


def test_health_and_metrics_endpoints():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        assert urllib.request.urlopen(base + "/healthz").status == 200
        urllib.request.urlopen(base + "/widget").read()
        text = urllib.request.urlopen(base + "/metrics").read().decode()
        assert 'app_http_requests_total{handler="item",status="200"} 1' in text
    finally:
        srv.shutdown()
