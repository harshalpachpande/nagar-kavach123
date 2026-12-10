"""WSGI entrypoint for NagarKavach (Vercel Python & EC2 Gunicorn behind Nginx)."""

import json
import mimetypes
import os
import threading
import time
from http import HTTPStatus

from local_server import (
    DASHBOARD_DIR,
    DB,
    SECURITY_HEADERS,
    _generate_qr_png,
    handle_api_get,
    handle_api_post,
    load_nodes,
    step_simulation,
)

_SIM_LOCK = threading.Lock()
_LAST_SIM_TS = 0.0

_EXTRA_MIME_TYPES = {
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
}


def _init_state() -> None:
    """Loads nodes and seeds initial telemetry on cold start."""
    global _LAST_SIM_TS
    if not DB["nodes"]:
        load_nodes()
        step_simulation(evaluate_zones=True)
        _LAST_SIM_TS = time.time()


def _ensure_fresh_simulation(force: bool = False) -> None:
    """Advances simulation lazily in serverless/WSGI workers when readings are stale."""
    global _LAST_SIM_TS
    with _SIM_LOCK:
        _init_state()
        now = time.time()
        if force or (now - _LAST_SIM_TS >= 2.5):
            step_simulation(evaluate_zones=True)
            _LAST_SIM_TS = now


def _status_line(code: int) -> str:
    try:
        phrase = HTTPStatus(code).phrase
    except ValueError:
        phrase = "OK"
    return f"{code} {phrase}"


def _json_response(start_response, status: int, data: dict):
    body = json.dumps(data).encode("utf-8")
    headers = [
        ("Content-Type", "application/json; charset=utf-8"),
        ("Content-Length", str(len(body))),
        *SECURITY_HEADERS,
    ]
    start_response(_status_line(status), headers)
    return [body]


def _serve_static(start_response, path: str):
    """Serves static files safely from DASHBOARD_DIR."""
    rel = path.lstrip("/")
    if rel == "favicon.ico":
        rel = "logo.png"
    elif rel in {"verify", "verify/"}:
        rel = "index.html"
    elif rel.startswith("dashboard/"):
        rel = rel[len("dashboard/"):]

    if not rel or rel.endswith("/"):
        rel = os.path.join(rel, "index.html") if rel else "index.html"

    base_real = os.path.realpath(DASHBOARD_DIR)
    target_real = os.path.realpath(os.path.join(base_real, rel))

    if os.path.commonpath([base_real, target_real]) != base_real or not os.path.isfile(target_real):
        return _json_response(start_response, 404, {"error": "Not found"})

    ext = os.path.splitext(target_real)[1].lower()
    content_type = _EXTRA_MIME_TYPES.get(ext) or mimetypes.guess_type(target_real)[0] or "application/octet-stream"

    with open(target_real, "rb") as f:
        data = f.read()

    headers = [
        ("Content-Type", content_type),
        ("Content-Length", str(len(data))),
        *SECURITY_HEADERS,
    ]
    start_response(_status_line(200), headers)
    return [data]


def app(environ, start_response):
    """WSGI application entrypoint."""
    method = environ.get("REQUEST_METHOD", "GET").upper()
    path = environ.get("PATH_INFO", "/") or "/"
    query_string = environ.get("QUERY_STRING", "") or ""

    if method == "OPTIONS":
        headers = [("Content-Length", "0"), *SECURITY_HEADERS]
        start_response(_status_line(200), headers)
        return [b""]

    if method == "GET":
        if path in {"/latest", "/alerts", "/zones", "/tickets", "/impact"}:
            _ensure_fresh_simulation()
        else:
            _init_state()

        if path.startswith("/qr/"):
            target_hash = path[len("/qr/"):].strip("/")
            png_bytes = _generate_qr_png(f"/verify?hash={target_hash}")
            headers = [
                ("Content-Type", "image/png"),
                ("Content-Length", str(len(png_bytes))),
                *SECURITY_HEADERS,
            ]
            start_response(_status_line(200), headers)
            return [png_bytes]

        api_result = handle_api_get(path, query_string)
        if api_result is not None:
            return _json_response(start_response, *api_result)
        return _serve_static(start_response, path)

    if method == "POST":
        _ensure_fresh_simulation()
        try:
            length = int(environ.get("CONTENT_LENGTH") or 0)
        except ValueError:
            length = 0
        raw_body = environ["wsgi.input"].read(length) if length > 0 and "wsgi.input" in environ else b"{}"
        try:
            body = json.loads(raw_body.decode("utf-8"))
        except Exception:
            body = {}

        status, data = handle_api_post(path, body)
        return _json_response(start_response, status, data)

    return _json_response(start_response, 405, {"error": "Method not allowed"})


application = app
_init_state()


if __name__ == "__main__":
    from wsgiref.simple_server import make_server

    port = int(os.environ.get("PORT", "8000"))
    print(f"NagarKavach WSGI app running on http://localhost:{port}")
    with make_server("", port, app) as httpd:
        httpd.serve_forever()
