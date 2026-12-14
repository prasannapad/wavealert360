import hmac
import json
import logging
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import azure.functions as func

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests import sql_support  # noqa: E402


def main():
    control = os.environ.get("WAVEALERT_TEST_CONTROL_TOKEN", "")
    if len(control) < 32:
        raise RuntimeError("Test server requires a random test control token.")
    sql_support.migrate()
    sql_support.install()
    import function_app

    function_app.transaction = sql_support.transaction
    sql_support.reset()
    port = int(os.environ.get("WAVEALERT_TEST_API_PORT", "4290"))

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_OPTIONS(self):
            self.reply(204, b"")

        def do_GET(self):
            self.dispatch()

        def do_POST(self):
            self.dispatch()

        def do_PUT(self):
            self.dispatch()

        def do_DELETE(self):
            self.dispatch()

        def reply(self, status, body, headers=None):
            self.send_response(status)
            for name, value in (headers or {"Content-Type": "application/json"}).items():
                self.send_header(name, value)
            origin = self.headers.get("Origin")
            if origin in ("http://localhost:4280", "http://127.0.0.1:4280"):
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Access-Control-Allow-Headers", "Authorization,Content-Type")
                self.send_header("Access-Control-Allow-Methods", "GET,POST,PUT,DELETE,OPTIONS")
                self.send_header("Vary", "Origin")
            self.end_headers()
            self.wfile.write(body)

        def dispatch(self):
            parsed = urlsplit(self.path)
            try:
                if parsed.path.startswith("/__test__/"):
                    if not hmac.compare_digest(self.headers.get("X-Test-Control", ""), control):
                        self.reply(403, b'{"error":"Test control authentication required"}')
                        return
                    if parsed.path == "/__test__/reset" and self.command == "POST":
                        value = sql_support.reset()
                    elif parsed.path == "/__test__/session" and self.command == "GET":
                        role = parse_qs(parsed.query).get("role", ["admin"])[0]
                        value = sql_support.session(f"http://127.0.0.1:{port}", role)
                    elif parsed.path == "/__test__/ready" and self.command == "GET":
                        value = {"ready": True, "database": os.environ["WAVEALERT_TEST_SQL_DATABASE"]}
                    else:
                        self.reply(404, b'{"error":"Unknown test endpoint"}')
                        return
                    self.reply(200, json.dumps(value).encode())
                    return
                size = int(self.headers.get("Content-Length", "0"))
                if size > 65536 or size < 0:
                    self.reply(413, b'{"error":"Request too large"}')
                    return
                body = self.rfile.read(size) if size else None
                params = {name: values[0] for name, values in parse_qs(parsed.query).items()}
                path = parsed.path.removeprefix("/api/v1/")
                request = func.HttpRequest(
                    self.command,
                    f"http://127.0.0.1:{port}{self.path}",
                    headers=dict(self.headers),
                    params=params,
                    route_params={"path": path},
                    body=body,
                )
                if parsed.path.startswith("/api/v1/"):
                    response = function_app.portal_api(request)
                elif parsed.path == "/api/device/v1/check-in":
                    response = function_app.device_api(request)
                elif parsed.path == "/api/health/live":
                    response = function_app.health(request)
                else:
                    self.reply(404, b'{"error":"Unknown endpoint"}')
                    return
                self.reply(response.status_code, response.get_body(), dict(response.headers))
            except Exception:
                logging.exception("Isolated test HTTP bridge failed.")
                self.reply(500, b'{"error":"Test bridge failed; inspect server log"}')

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    try:
        server.serve_forever()
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
