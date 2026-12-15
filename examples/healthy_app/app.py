"""Tiny inventory service used to demo the agent."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json

STOCK = {"widget": 12, "gadget": 0}


def available(item: str) -> bool:
    return STOCK.get(item, 0) > 0


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        item = self.path.strip("/")
        body = json.dumps({"item": item, "available": available(item)}).encode()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    HTTPServer(("0.0.0.0", 8000), Handler).serve_forever()  # port = 8000
