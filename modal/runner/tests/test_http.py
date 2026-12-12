"""Routes HTTP de l'exécuteur : formes exactes du README."""
import json
import os
import subprocess
import sys
import time
import unittest

from .helpers import DEF_ONE, KEY, MODAL_ROOT, TOKEN, Bench

JOB_KEYS = {"job_id", "op", "state", "step", "result", "error_code"}


class HttpTests(Bench):
    def test_health_sans_cle(self):
        self.assertEqual(self.request("GET", "/health", key=None), (200, {"ok": True}))

    def test_cle_exigee(self):
        body = {"op": "check", "token": TOKEN}
        for key in (None, "", "faux", KEY[:-1] + "x", KEY + "x"):
            self.assertEqual(self.request("POST", "/jobs", body, key=key),
                             (401, {"code": "unauthorized"}), key)
        self.assertEqual(self.request("GET", "/jobs/" + "0" * 32, key="faux"),
                         (401, {"code": "unauthorized"}))
        self.assertEqual(self.request("DELETE", "/jobs/" + "0" * 32, key=None),
                         (401, {"code": "unauthorized"}))
        self.assertEqual(self.modal_args(), [])

    def test_400_champ_par_champ(self):
        base = {"op": "build", "token": TOKEN, "environment": "lab-mon-app", "definition": DEF_ONE}
        cases = [
            ({**base, "op": "deploy"}, "op"),
            ({k: v for k, v in base.items() if k != "op"}, "op"),
            ({k: v for k, v in base.items() if k != "token"}, "token"),
            ({**base, "token": "ak-x"}, "token"),
            ({**base, "token": {"token_id": 1, "token_secret": "as-x"}}, "token"),
            ({**base, "token": {"token_id": "ak-x"}}, "token"),
            ({**base, "token": {"token_id": "ak-x", "token_secret": "as-x", "autre": "y"}}, "token"),
            ({**base, "environment": "mon-app"}, "environment"),
            ({**base, "environment": "lab-Mon"}, "environment"),
            ({k: v for k, v in base.items() if k != "environment"}, "environment"),
            ({**base, "key_id": "ak-123"}, "key_id"),
            ({**base, "key_id": "wk-12 3"}, "key_id"),
            ({**base, "foo": 1}, "foo"),
            ({k: v for k, v in base.items() if k != "definition"}, "definition"),
            ({**base, "definition": []}, "definition"),
            ({"op": "rotate", "token": TOKEN, "environment": "lab-x"}, "key_id"),
            ({"op": "destroy", "token": TOKEN, "environment": "lab-x"}, "definition"),
            ([], "body"),
        ]
        for body, field in cases:
            self.assertEqual(self.request("POST", "/jobs", body),
                             (400, {"code": "invalid", "field": field}), (body, field))
        self.assertEqual(self.request("POST", "/jobs", raw=b"{pas du json"),
                         (400, {"code": "invalid", "field": "body"}))
        self.assertEqual(self.modal_args(), [])

    def test_check_et_billing_ignorent_environnement(self):
        st, data = self.request("POST", "/jobs", {"op": "check", "token": TOKEN,
                                                  "environment": "nimporte"})
        self.assertEqual(st, 202)
        self.assertEqual(set(data), {"job_id"})
        self.assertRegex(data["job_id"], r"^[0-9a-f]{32}$")
        self.wait(data["job_id"])

    def test_404(self):
        self.assertEqual(self.request("GET", "/jobs/" + "a" * 32), (404, {"code": "not_found"}))
        self.assertEqual(self.request("GET", "/jobs/xyz"), (404, {"code": "not_found"}))
        self.assertEqual(self.request("GET", "/autre"), (404, {"code": "not_found"}))
        self.assertEqual(self.request("POST", "/autre", {}), (404, {"code": "not_found"}))

    def test_413(self):
        raw = json.dumps({"op": "check", "token": TOKEN, "x": "a" * (64 * 1024)}).encode()
        self.assertEqual(self.request("POST", "/jobs", raw=raw), (413, {"code": "too_large"}))

    def test_forme_get_et_delete_204(self):
        jid = self.submit({"op": "check", "token": TOKEN})
        data = self.wait(jid)
        self.assertEqual(set(data), JOB_KEYS)
        self.assertEqual(data, {"job_id": jid, "op": "check", "state": "succeeded", "step": "check",
                                "result": {}, "error_code": None})
        st, body = self.request("DELETE", f"/jobs/{jid}")
        self.assertEqual((st, body), (204, None))
        self.assertEqual(self.request("GET", f"/jobs/{jid}"), (404, {"code": "not_found"}))
        self.assertEqual(self.request("DELETE", f"/jobs/{jid}")[0], 204)

    def test_429_au_sixieme_job(self):
        release = os.path.join(self.tmp, "release")
        started = os.path.join(self.tmp, "started")
        self.set_rules([{"match": ["token", "info"], "touch": started, "wait_for": release}])
        ids = [self.submit({"op": "check", "token": TOKEN}) for _ in range(5)]
        self.assertEqual(self.request("POST", "/jobs", {"op": "check", "token": TOKEN}),
                         (429, {"code": "queue_full"}))
        self.wait_file(started)
        states = [self.request("GET", f"/jobs/{j}")[1]["state"] for j in ids]
        self.assertEqual(states, ["running"] + ["queued"] * 4)
        open(release, "w").close()
        for j in ids:
            self.assertEqual(self.wait(j)["state"], "succeeded")
        # La file s'est vidée : on peut de nouveau soumettre.
        self.wait(self.submit({"op": "check", "token": TOKEN}))

    def test_delete_job_en_attente(self):
        release = os.path.join(self.tmp, "release")
        self.set_rules([{"match": ["token", "info"], "wait_for": release}])
        first = self.submit({"op": "check", "token": TOKEN})
        second = self.submit({"op": "check", "token": TOKEN})
        self.assertEqual(self.request("DELETE", f"/jobs/{second}")[0], 204)
        open(release, "w").close()
        self.wait(first)
        time.sleep(0.2)
        self.assertEqual(len(self.modal_args()), 1)   # le job oublié n'a jamais tourné


class TtlTests(Bench):
    settings_overrides = {"finished_ttl": 0.3}

    def test_job_oublie_apres_ttl(self):
        jid = self.submit({"op": "check", "token": TOKEN})
        self.wait(jid)
        time.sleep(0.4)
        self.assertEqual(self.request("GET", f"/jobs/{jid}"), (404, {"code": "not_found"}))


class StartupTests(unittest.TestCase):
    def _start(self, key):
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "PYTHONPATH": MODAL_ROOT,
               "LAB_MODAL_ROOT": MODAL_ROOT, "PYTHONDONTWRITEBYTECODE": "1"}
        if key is not None:
            env["OAUTH_HUB_RUNNER_KEY"] = key
        return subprocess.run([sys.executable, "-m", "runner.server"], cwd=MODAL_ROOT, env=env,
                              capture_output=True, text=True, timeout=10)

    def test_refuse_de_demarrer_sans_cle(self):
        for key in (None, "", "x" * 31):
            r = self._start(key)
            self.assertEqual(r.returncode, 2, key)
            self.assertIn("OAUTH_HUB_RUNNER_KEY", r.stderr)
            if key:
                self.assertNotIn(key, r.stderr)
