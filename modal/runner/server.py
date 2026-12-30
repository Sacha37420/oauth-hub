"""Serveur HTTP de l'exécuteur Modal (bibliothèque standard seulement). Protocole : ../README.md.

    OAUTH_HUB_RUNNER_KEY=<≥ 32 caractères> python -m runner.server

Écoute 0.0.0.0:8080 (réseau interne de la pile oauth-hub seulement). Journal sur stderr.
"""
import hmac
import json
import os
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .catalogue import CatalogueError, load_catalogue
from .jobs import JobQueue, QueueFull
from .modalcli import Settings

MAX_BODY = 64 * 1024
MIN_KEY_LEN = 32
OPS = ("check", "build", "destroy", "rotate", "billing", "runtime")
READ_OPS = ("runtime",)   # file à part : un build (jusqu'à 90 min) ne cache pas l'état du modèle
FIELDS = {"op", "token", "environment", "definition", "key_id"}
ENV_RE = re.compile(r"^lab-[a-z][a-z0-9-]{0,62}$")
KEY_ID_RE = re.compile(r"^wk-[A-Za-z0-9]+$")
JOB_PATH_RE = re.compile(r"^/jobs/([0-9a-f]{32})$")
NEEDS_ENV = ("build", "destroy", "rotate", "runtime")
NEEDS_DEFINITION = ("build", "destroy", "runtime")


def stderr_log(line):
    sys.stderr.write(line + "\n")
    sys.stderr.flush()


class BadRequest(Exception):
    def __init__(self, field):
        super().__init__(field)
        self.field = field


def validate_job_request(body):
    """Rend (op, payload) ou lève BadRequest(field). Ne garde que ce dont l'op a besoin."""
    if not isinstance(body, dict):
        raise BadRequest("body")
    for k in body:
        if k not in FIELDS:
            raise BadRequest(k if isinstance(k, str) and len(k) <= 64 else "body")
    op = body.get("op")
    if op not in OPS:
        raise BadRequest("op")
    tok = body.get("token")
    if (not isinstance(tok, dict) or set(tok) != {"token_id", "token_secret"}
            or not all(isinstance(tok[k], str) and 0 < len(tok[k]) <= 256
                       and tok[k].isprintable() and not any(c.isspace() for c in tok[k])
                       for k in ("token_id", "token_secret"))):
        raise BadRequest("token")
    payload = {"token": {"token_id": tok["token_id"], "token_secret": tok["token_secret"]}}
    if op in NEEDS_ENV:
        env = body.get("environment")
        if not isinstance(env, str) or not ENV_RE.match(env):
            raise BadRequest("environment")
        payload["environment"] = env
    if op in NEEDS_DEFINITION:
        if not isinstance(body.get("definition"), dict):
            raise BadRequest("definition")
        payload["definition"] = body["definition"]   # validée en profondeur par le job
    if "key_id" in body and body["key_id"] is not None:
        if not isinstance(body["key_id"], str) or not KEY_ID_RE.match(body["key_id"]):
            raise BadRequest("key_id")
        if op in ("build", "destroy", "rotate"):
            payload["key_id"] = body["key_id"]
    if op == "rotate" and "key_id" not in payload:
        raise BadRequest("key_id")
    return op, payload


def make_handler(key, queue, read_queue, log):
    key_b = key.encode()

    class Handler(BaseHTTPRequestHandler):
        server_version = "modal-runner"
        sys_version = ""
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):   # pas de journal d'accès (chemins sans secret, mais inutile)
            pass

        def _send(self, status, obj=None):
            data = b"" if obj is None else json.dumps(obj).encode()
            self.send_response(status)
            if obj is not None:
                self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if data:
                self.wfile.write(data)

        def _authorized(self):
            given = self.headers.get("X-Runner-Key", "")
            return hmac.compare_digest(given.encode("utf-8", "replace"), key_b)

        def _guard(self):
            if not self._authorized():
                self._drain()
                self._send(401, {"code": "unauthorized"})
                return False
            return True

        def _drain(self):
            # Ne lit un corps que s'il est petit ; sinon la connexion sera fermée.
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = 0
            if 0 < n <= MAX_BODY:
                self.rfile.read(n)
            elif n > MAX_BODY:
                self._discard(n)
                self.close_connection = True

        def _discard(self, n):
            # Lit (sans garder) un corps trop gros jusqu'à 1 Mio pour que le client reçoive la
            # réponse ; au-delà, la connexion est simplement fermée après la réponse.
            left = min(n, 1024 * 1024)
            while left > 0:
                chunk = self.rfile.read(min(left, 65536))
                if not chunk:
                    break
                left -= len(chunk)

        def do_GET(self):
            if self.path == "/health":
                return self._send(200, {"ok": True})
            if not self._guard():
                return
            m = JOB_PATH_RE.match(self.path)
            job = (queue.get(m.group(1)) or read_queue.get(m.group(1))) if m else None
            if job is None:
                return self._send(404, {"code": "not_found"})
            self._send(200, job)

        def do_DELETE(self):
            if not self._guard():
                return
            m = JOB_PATH_RE.match(self.path)
            if not m:
                return self._send(404, {"code": "not_found"})
            for q in (queue, read_queue):   # idempotent : 204 même si déjà oublié
                q.delete(m.group(1))
            self._send(204)

        def do_POST(self):
            if not self._guard():
                return
            if self.path != "/jobs":
                self._drain()
                return self._send(404, {"code": "not_found"})
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = -1
            if n > MAX_BODY:
                self._discard(n)
                self.close_connection = True
                return self._send(413, {"code": "too_large"})
            if n < 0:
                self.close_connection = True
                return self._send(400, {"code": "invalid", "field": "body"})
            raw = self.rfile.read(n) if n else b""
            try:
                body = json.loads(raw.decode("utf-8"))
                op, payload = validate_job_request(body)
            except BadRequest as exc:
                return self._send(400, {"code": "invalid", "field": exc.field})
            except (ValueError, UnicodeDecodeError):
                return self._send(400, {"code": "invalid", "field": "body"})
            try:
                job_id = (read_queue if op in READ_OPS else queue).submit(op, payload)
            except QueueFull:
                return self._send(429, {"code": "queue_full"})
            log(f"modal-runner job={job_id[:8]} op={op} reçu")
            self._send(202, {"job_id": job_id})

        def _not_found(self):
            if not self._guard():
                return
            self._drain()
            self._send(404, {"code": "not_found"})

        do_PUT = do_PATCH = _not_found

    return Handler


def build_server(*, key, settings, host="0.0.0.0", port=8080, log=stderr_log):
    if not key or len(key) < MIN_KEY_LEN:
        raise ValueError("OAUTH_HUB_RUNNER_KEY absente ou trop courte (32 caractères au moins)")
    catalogue = load_catalogue(os.path.join(settings.root, "catalogue.json"))
    queue = JobQueue(settings, catalogue, log)
    read_queue = JobQueue(settings, catalogue, log)
    httpd = ThreadingHTTPServer((host, port), make_handler(key, queue, read_queue, log))
    httpd.daemon_threads = True
    httpd.queue = queue
    httpd.read_queue = read_queue
    return httpd


def main():
    key = os.environ.pop("OAUTH_HUB_RUNNER_KEY", "")
    if not key or len(key) < MIN_KEY_LEN:
        stderr_log("modal-runner : OAUTH_HUB_RUNNER_KEY absente ou trop courte (32 caractères au moins) ; arrêt")
        return 2
    settings = Settings()
    try:
        httpd = build_server(key=key, settings=settings)
    except CatalogueError as exc:
        stderr_log(f"modal-runner : catalogue invalide ({exc}) ; arrêt")
        return 2
    except (OSError, ValueError) as exc:
        stderr_log(f"modal-runner : démarrage impossible ({type(exc).__name__})")
        return 2
    stderr_log("modal-runner : à l'écoute sur 0.0.0.0:8080")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
