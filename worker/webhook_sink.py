"""A local webhook receiver for demos and tests: POST /hook stores the body, GET /received lists the last ones.

It is not a security tool and it binds to the private compose network only. It lets you see exactly what a Slack, Discord or
Teams webhook would receive, and lets CI prove that a notification really left the notifier.
"""
import json
import os
import threading
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

RECEIVED: deque = deque(maxlen=200)
DELIVERY_KEYS: deque = deque(maxlen=RECEIVED.maxlen)
LOCK = threading.Lock()
FAIL_NEXT = {"count": 0}  # POST /fail?count=2 makes the next two deliveries answer 500, to demonstrate retries


class Handler(BaseHTTPRequestHandler):
    def _send(self, status: int, body: object) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802 - http.server naming
        if self.path == "/received":
            self._send(200, list(RECEIVED))
        elif self.path == "/health":
            self._send(200, {"status": "ok", "received": len(RECEIVED)})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        length = min(int(self.headers.get("Content-Length") or 0), 65536)
        raw = self.rfile.read(length)
        if self.path.startswith("/fail"):
            FAIL_NEXT["count"] = int(self.path.partition("count=")[2] or 1)
            return self._send(200, {"failing_next": FAIL_NEXT["count"]})
        if self.path != "/hook":
            return self._send(404, {"error": "not found"})
        if FAIL_NEXT["count"] > 0:
            FAIL_NEXT["count"] -= 1
            return self._send(500, {"error": "induced failure"})
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            return self._send(400, {"error": "body is not JSON"})
        key = self.headers.get("Idempotency-Key")
        with LOCK:
            if not key or key not in DELIVERY_KEYS:
                RECEIVED.append(payload)
                DELIVERY_KEYS.append(key)
        return self._send(200, {"ok": True})

    def log_message(self, *_args: object) -> None:  # keep container logs quiet
        return


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", int(os.getenv("PORT", "9000"))), Handler).serve_forever()
