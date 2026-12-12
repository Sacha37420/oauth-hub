"""Opérations : build, rotate, destroy, billing, check, délais, définition invalide."""
import json
import os
import time

from runner.catalogue import load_catalogue

from .helpers import (DEF_ONE, DEF_THREE, MODAL_ROOT, NEW_KEY_ID, NEW_KEY_SECRET, TOKEN, Bench)

ENV = "lab-mon-app"
CATALOGUE = load_catalogue(os.path.join(MODAL_ROOT, "catalogue.json"))


def build_body(definition=DEF_ONE, **extra):
    return {"op": "build", "token": TOKEN, "environment": ENV, "definition": definition, **extra}


class BuildTests(Bench):
    def test_build_complet_environnement_absent(self):
        job = self.run_job(build_body(DEF_THREE, key_id="wk-OLDKEY1"))
        self.assertEqual(job["state"], "succeeded", job)
        self.assertEqual(job["result"], {
            "endpoints": {"chat": "https://ws--chat-server.modal.run",
                          "lecture": "https://ws--lecture-server.modal.run",
                          "dessin": "https://ws--dessin-server.modal.direct"},
            "key_id": NEW_KEY_ID, "key_secret": NEW_KEY_SECRET})
        app = lambda k: os.path.join(MODAL_ROOT, "kinds", k, "app.py")
        self.assertEqual(self.modal_args(), [
            ["environment", "list", "--json"],
            ["environment", "create", ENV],
            ["deploy", "-e", ENV, app("chat")],
            ["deploy", "-e", ENV, app("ocr")],
            ["deploy", "-e", ENV, app("image")],
            ["workspace", "proxy-tokens", "create", "--name", ENV, "--json"],
            ["workspace", "proxy-tokens", "allow", NEW_KEY_ID, ENV],
            ["workspace", "proxy-tokens", "delete", "wk-OLDKEY1", "-y"],
        ])
        deploys = {c["env"]["LAB_SERVICE"]: c["env"] for c in self.calls()
                   if c["prog"] == "modal" and c["args"][0] == "deploy"}
        for svc in DEF_THREE["services"]:
            m = CATALOGUE["models"][svc["model"]]
            env = deploys[svc["name"]]
            self.assertEqual(env["LAB_MODEL_ID"], svc["model"])
            self.assertEqual(env["LAB_HF_REPO"], m["hf_repo"])
            self.assertEqual(env["LAB_HF_REVISION"], m["revision"])
            self.assertEqual(env["LAB_GPU"], m["gpu"])
            self.assertEqual(env["LAB_TOOL_CALL_PARSER"], m.get("tool_call_parser", ""))
            self.assertEqual(env["LAB_MAX_MODEL_LEN"], str(m.get("max_model_len", "")))
        geturls = [c for c in self.calls() if c["prog"] == "fakepython"]
        self.assertEqual([c["env"]["LAB_SERVICE"] for c in geturls], ["chat", "lecture", "dessin"])
        for c in geturls:
            self.assertEqual(c["env"]["LAB_ENV"], ENV)
            self.assertTrue(c["argv"][1].endswith("runner/geturl.py"))
            self.assertEqual(len(c["argv"]), 2)

    def test_build_environnement_present(self):
        self.set_rules([{"match": ["environment", "list", "--json"],
                         "stdout": json.dumps([{"name": "main"}, {"name": ENV}])}])
        job = self.run_job(build_body())
        self.assertEqual(job["state"], "succeeded", job)
        args = self.modal_args()
        self.assertNotIn(["environment", "create", ENV], args)
        self.assertFalse(any(a[:3] == ["workspace", "proxy-tokens", "delete"] for a in args))

    def test_build_avec_titre_v7(self):
        # I1.4 v7 : le backend transmet la définition telle qu'enregistrée, `title` compris ;
        # le déploiement est exactement celui de la même définition sans titre.
        job = self.run_job(build_body({**DEF_ONE, "title": "Mon app"}))
        self.assertEqual(job["state"], "succeeded", job)
        avec = self.modal_args()
        self.assertTrue(any(a[0] == "deploy" for a in avec))
        self.assertFalse(any("Mon app" in " ".join(a) for a in avec))
        deploys = [c["env"] for c in self.calls() if c["prog"] == "modal" and c["args"][0] == "deploy"]
        self.assertFalse(any("Mon app" in v for env in deploys for v in env.values()))

    def test_build_titre_invalide(self):
        job = self.run_job(build_body({**DEF_ONE, "title": "<script>"}))
        self.assertEqual((job["state"], job["error_code"]), ("failed", "invalid_definition"))
        self.assertEqual(self.modal_args(), [])

    def test_url_hors_modal(self):
        for url in ("https://evil.example.com/", "http://ws--chat.modal.run",
                    "https://modal.run.evil.com", "https://user:pw@x.modal.run", ""):
            with self.subTest(url=url):
                self.set_rules([{"match": ["geturl", "chat"], "stdout": url + "\n"}])
                job = self.run_job(build_body())
                self.assertEqual((job["state"], job["error_code"], job["step"]),
                                 ("failed", "url_missing", "url:chat"))
                self.assertIsNone(job["result"])

    def test_url_absente_code_3(self):
        self.set_rules([{"match": ["geturl", "chat"], "rc": 3}])
        job = self.run_job(build_body())
        self.assertEqual(job["error_code"], "url_missing")

    def test_allow_en_echec_supprime_le_jeton_neuf(self):
        self.set_rules([{"match": ["workspace", "proxy-tokens", "allow"], "rc": 1,
                         "stderr": "Error: refused\n"}])
        job = self.run_job(build_body(key_id="wk-OLDKEY1"))
        self.assertEqual((job["state"], job["error_code"]), ("failed", "scope_failed"))
        args = self.modal_args()
        self.assertIn(["workspace", "proxy-tokens", "delete", NEW_KEY_ID, "-y"], args)
        self.assertNotIn(["workspace", "proxy-tokens", "delete", "wk-OLDKEY1", "-y"], args)

    def test_suppression_ancienne_cle_en_echec_ne_fait_pas_echouer(self):
        self.set_rules([{"match": ["workspace", "proxy-tokens", "delete"], "rc": 1}])
        job = self.run_job(build_body(key_id="wk-OLDKEY1"))
        self.assertEqual(job["state"], "succeeded", job)
        self.assertEqual(job["result"]["key_id"], NEW_KEY_ID)

    def test_deploy_en_echec(self):
        self.set_rules([{"match": ["deploy"], "rc": 1, "stderr": "Traceback…\n"}])
        job = self.run_job(build_body())
        self.assertEqual((job["error_code"], job["step"]), ("deploy_failed", "deploy:chat"))

    def test_environnement_en_echec(self):
        self.set_rules([{"match": ["environment", "create"], "rc": 1}])
        self.assertEqual(self.run_job(build_body())["error_code"], "environment_failed")

    def test_proxy_token_illisible(self):
        self.set_rules([{"match": ["workspace", "proxy-tokens", "create"], "stdout": "{}"}])
        self.assertEqual(self.run_job(build_body())["error_code"], "proxy_token_failed")

    def test_definition_hors_catalogue(self):
        bad = [
            {"version": 1, "provider": "modal",
             "services": [{"name": "chat", "kind": "chat", "model": "gpt-4"}]},
            {"version": 1, "provider": "modal",
             "services": [{"name": "chat", "kind": "image", "model": "qwen3-4b-instruct"}]},
            {"version": 1, "provider": "modal", "services": []},
            {"version": 1, "provider": "modal",
             "services": [{"name": "a", "kind": "chat", "model": "qwen3-4b-instruct"},
                          {"name": "a", "kind": "chat", "model": "qwen3-4b-instruct"}]},
            {"version": 1, "provider": "autre", "services": DEF_ONE["services"]},
            {**DEF_ONE, "extra": 1},
            {"version": 1, "provider": "modal",
             "services": [{"name": "chat", "kind": "chat", "model": "qwen3-4b-instruct",
                           "gpu": "H100"}]},
        ]
        for d in bad:
            with self.subTest(d=d):
                job = self.run_job(build_body(d))
                self.assertEqual((job["state"], job["error_code"]), ("failed", "invalid_definition"))
        self.assertEqual(self.modal_args(), [])


class RotateDestroyTests(Bench):
    def test_rotate(self):
        job = self.run_job({"op": "rotate", "token": TOKEN, "environment": ENV, "key_id": "wk-OLD9"})
        self.assertEqual(job["result"], {"key_id": NEW_KEY_ID, "key_secret": NEW_KEY_SECRET})
        self.assertEqual(self.modal_args(), [
            ["workspace", "proxy-tokens", "create", "--name", ENV, "--json"],
            ["workspace", "proxy-tokens", "allow", NEW_KEY_ID, ENV],
            ["workspace", "proxy-tokens", "delete", "wk-OLD9", "-y"],
        ])

    def test_destroy(self):
        job = self.run_job({"op": "destroy", "token": TOKEN, "environment": ENV,
                            "definition": DEF_THREE, "key_id": "wk-OLD9"})
        self.assertEqual((job["state"], job["result"]), ("succeeded", {}))
        self.assertEqual(self.modal_args(), [
            ["app", "stop", "chat", "-e", ENV, "-y"],
            ["app", "stop", "lecture", "-e", ENV, "-y"],
            ["app", "stop", "dessin", "-e", ENV, "-y"],
            ["workspace", "proxy-tokens", "delete", "wk-OLD9", "-y"],
        ])

    def test_destroy_app_absente(self):
        self.set_rules([{"match": ["app", "stop"], "rc": 1, "stderr": "NotFoundError: App not found\n"}])
        job = self.run_job({"op": "destroy", "token": TOKEN, "environment": ENV, "definition": DEF_ONE})
        self.assertEqual(job["state"], "succeeded", job)

    def test_destroy_modal_injoignable(self):
        self.set_rules([{"match": ["app", "stop"], "rc": 1,
                         "stderr": "ConnectionError: could not connect\n"}])
        job = self.run_job({"op": "destroy", "token": TOKEN, "environment": ENV, "definition": DEF_ONE})
        self.assertEqual((job["error_code"], job["step"]), ("modal_unavailable", "stop:chat"))


class CheckBillingTests(Bench):
    def test_billing(self):
        job = self.run_job({"op": "billing", "token": TOKEN})
        self.assertEqual(job["result"], {"cost_month_usd": 3.25})
        self.assertEqual(self.modal_args(), [["billing", "summary", "--json"]])

    def test_billing_illisible(self):
        for rule in ({"stdout": "pas du json"}, {"rc": 1}, {"stdout": '{"metered_cost": "abc"}'}):
            with self.subTest(rule=rule):
                self.set_rules([{"match": ["billing"], **rule}])
                job = self.run_job({"op": "billing", "token": TOKEN})
                self.assertEqual(job["error_code"], "billing_unavailable")

    def test_check_accepte(self):
        job = self.run_job({"op": "check", "token": TOKEN})
        self.assertEqual((job["state"], job["result"]), ("succeeded", {}))
        self.assertEqual(self.modal_args(), [["token", "info"]])

    def test_check_refuse(self):
        for err in ("AuthError: Token ID and secret must both be configured.",
                    "grpclib.exceptions.GRPCError: (Status.UNAUTHENTICATED, 'Invalid token')",
                    "Error: Token missing. Could not authenticate client."):
            with self.subTest(err=err):
                self.set_rules([{"match": ["token", "info"], "rc": 1, "stderr": err + "\n"}])
                job = self.run_job({"op": "check", "token": TOKEN})
                self.assertEqual((job["state"], job["error_code"]), ("failed", "credential_refused"))

    def test_check_injoignable(self):
        for err in ("ConnectionError: Could not connect to the Modal server.",
                    "OSError: [Errno -3] Temporary failure in name resolution", ""):
            with self.subTest(err=err):
                self.set_rules([{"match": ["token", "info"], "rc": 1, "stderr": err}])
                job = self.run_job({"op": "check", "token": TOKEN})
                self.assertEqual(job["error_code"], "modal_unavailable")


class TimeoutTests(Bench):
    settings_overrides = {"default_timeout": 1, "deploy_timeout": 1}

    def _alive(self, pid):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        try:   # zombie = mort
            with open(f"/proc/{pid}/stat") as f:
                return f.read().split(")")[-1].split()[0] != "Z"
        except FileNotFoundError:
            return False

    def test_delai_check(self):
        started = os.path.join(self.tmp, "started")
        self.set_rules([{"match": ["token", "info"], "sleep": 20, "touch": started}])
        t0 = time.monotonic()
        job = self.run_job({"op": "check", "token": TOKEN})
        self.assertLess(time.monotonic() - t0, 10)
        self.assertEqual((job["state"], job["error_code"]), ("failed", "timeout"))
        with open(started) as f:
            pid = int(f.read())
        self.assertFalse(self._alive(pid))

    def test_delai_deploy(self):
        self.set_rules([{"match": ["deploy"], "sleep": 20}])
        job = self.run_job(build_body())
        self.assertEqual((job["error_code"], job["step"]), ("timeout", "deploy:chat"))
