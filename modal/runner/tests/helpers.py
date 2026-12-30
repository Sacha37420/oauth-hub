"""Banc d'essai : faux `modal` en tête du PATH, serveur réel sur 127.0.0.1, journal capturé."""
import http.client
import json
import os
import shutil
import stat
import sys
import tempfile
import threading
import time
import unittest

from runner.modalcli import Settings
from runner.server import build_server

MODAL_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
FAKE_SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_modal.py")

KEY = "k" * 40
TOKEN_ID = "ak-TESTID1234567890"
TOKEN_SECRET = "as-TESTSECRET0987654321"
TOKEN = {"token_id": TOKEN_ID, "token_secret": TOKEN_SECRET}
NEW_KEY_ID = "wk-NEWKEY123"
NEW_KEY_SECRET = "ws-NEWSECRET456"

DEF_ONE = {"version": 1, "provider": "modal",
           "services": [{"name": "chat", "kind": "chat", "model": "qwen3-4b-instruct"}]}
DEF_THREE = {"version": 1, "provider": "modal",
             "services": [{"name": "chat", "kind": "chat", "model": "qwen3-4b-instruct"},
                          {"name": "lecture", "kind": "ocr", "model": "deepseek-ocr"},
                          {"name": "dessin", "kind": "image", "model": "sdxl-turbo"}]}


def default_rules():
    return [
        {"match": ["token", "info"], "stdout": "Token: ak-TESTID1234567890\nWorkspace: w\n"},
        {"match": ["billing", "summary", "--json"],
         "stdout": json.dumps({"metered_cost": "3.25", "billed_cost": "0"})},
        {"match": ["environment", "list", "--json"],
         "stdout": json.dumps([{"name": "main", "web_suffix": "", "active": "True"}])},
        {"match": ["environment", "create"], "stdout": "created\n"},
        {"match": ["deploy"], "stdout": "✓ App deployed\n"},
        {"match": ["workspace", "proxy-tokens", "create"],
         "stdout": json.dumps({"Modal-Key": NEW_KEY_ID, "Modal-Secret": NEW_KEY_SECRET,
                               "Authorization": f"Bearer {NEW_KEY_ID}.{NEW_KEY_SECRET}"})},
        {"match": ["workspace", "proxy-tokens", "allow"], "stdout": "allowed\n"},
        {"match": ["workspace", "proxy-tokens", "delete"], "stdout": "deleted\n"},
        {"match": ["app", "stop"], "stdout": "stopped\n"},
        {"match": ["geturl", "chat"], "stdout": "https://ws--chat-server.modal.run\n"},
        {"match": ["geturl", "lecture"], "stdout": "https://ws--lecture-server.modal.run\n"},
        {"match": ["geturl", "dessin"], "stdout": "https://ws--dessin-server.modal.direct\n"},
    ]


class Bench(unittest.TestCase):
    settings_overrides = {}

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="modal-runner-test-")
        self.bin = os.path.join(self.tmp, "bin")
        self.jobtmp = os.path.join(self.tmp, "jobtmp")
        os.makedirs(self.bin)
        os.makedirs(self.jobtmp)
        with open(FAKE_SRC, encoding="utf-8") as f:
            src = f"#!{sys.executable}\n" + f.read()
        for name in ("modal", "fakepython"):
            p = os.path.join(self.bin, name)
            with open(p, "w", encoding="utf-8") as f:
                f.write(src)
            os.chmod(p, stat.S_IRWXU)
        self.set_rules([])
        # Présente dans l'environnement de l'exécuteur : ne doit jamais atteindre un sous-processus.
        self._old_key = os.environ.get("OAUTH_HUB_RUNNER_KEY")
        os.environ["OAUTH_HUB_RUNNER_KEY"] = KEY
        kw = dict(root=MODAL_ROOT, modal_bin="modal",
                  python_bin=os.path.join(self.bin, "fakepython"),
                  path=self.bin + os.pathsep + os.environ.get("PATH", "/usr/bin:/bin"),
                  tmp_dir=self.jobtmp)
        kw.update(self.settings_overrides)
        self.settings = Settings(**kw)
        self.logs = []
        self._log_lock = threading.Lock()

        def log(line):
            with self._log_lock:
                self.logs.append(line)

        self.httpd = build_server(key=KEY, settings=self.settings, host="127.0.0.1", port=0, log=log)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.responses = []

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.queue.stop()
        self.httpd.read_queue.stop()
        self.httpd.server_close()
        if self._old_key is None:
            os.environ.pop("OAUTH_HUB_RUNNER_KEY", None)
        else:
            os.environ["OAUTH_HUB_RUNNER_KEY"] = self._old_key
        # Libère tout faux `modal` encore en attente.
        open(os.path.join(self.tmp, "release"), "w").close()
        time.sleep(0.05)
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ------------------------------------------------------------------ faux modal
    def set_rules(self, rules):
        with open(os.path.join(self.bin, "scenario.json"), "w", encoding="utf-8") as f:
            json.dump({"rules": list(rules) + default_rules()}, f)

    def calls(self):
        p = os.path.join(self.bin, "calls.jsonl")
        if not os.path.exists(p):
            return []
        with open(p, encoding="utf-8") as f:
            return [json.loads(l) for l in f if l.strip()]

    def modal_args(self):
        return [c["args"] for c in self.calls() if c["prog"] == "modal"]

    # ------------------------------------------------------------------ HTTP
    def request(self, method, path, body=None, key=KEY, raw=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = dict(headers or {})
        if key is not None:
            h["X-Runner-Key"] = key
        data = raw if raw is not None else (None if body is None else json.dumps(body).encode())
        if data is not None:
            h["Content-Type"] = "application/json"
        conn.request(method, path, body=data, headers=h)
        resp = conn.getresponse()
        text = resp.read().decode()
        conn.close()
        self.responses.append(text)
        return resp.status, (json.loads(text) if text else None)

    def submit(self, body):
        status, data = self.request("POST", "/jobs", body)
        self.assertEqual(status, 202, data)
        return data["job_id"]

    def wait(self, job_id, timeout=20):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            status, data = self.request("GET", f"/jobs/{job_id}")
            self.assertEqual(status, 200, data)
            if data["state"] in ("succeeded", "failed"):
                return data
            time.sleep(0.03)
        self.fail(f"job {job_id} non terminé")

    def run_job(self, body, timeout=20):
        return self.wait(self.submit(body), timeout)

    def wait_file(self, path, timeout=10):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if os.path.exists(path) and os.path.getsize(path) > 0:
                return
            time.sleep(0.02)
        self.fail(f"{path} jamais écrit")

    def all_logs(self):
        with self._log_lock:
            return "\n".join(self.logs)
