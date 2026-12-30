"""Opération `runtime` : état d'un service d'après la liste des conteneurs et les journaux."""
import json
import os
from datetime import datetime, timedelta, timezone

from .helpers import DEF_ONE, DEF_THREE, TOKEN, Bench

ENV = "lab-mon-app"
SECRET_LINE = "INFO prompt: 'contenu privé de l'utilisateur'"


def body(definition=DEF_ONE, **extra):
    return {"op": "runtime", "token": TOKEN, "environment": ENV, "definition": definition, **extra}


def containers(*rows):
    return {"match": ["container", "list"], "stdout": json.dumps(
        [{"container_id": c, "app_id": "ap-1", "app_name": n, "start_time": t} for c, n, t in rows])}


def ago(seconds):
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat(sep=" ", timespec="seconds")


def app_logs(text, container=None, **extra):
    match = ["app", "logs", "chat", "-e", ENV, "--since", "15m", "--tail", "400"]
    return {"match": match + (["--container", container] if container else []), "stdout": text, **extra}


class RuntimeTests(Bench):
    def chat(self, *rules):
        self.set_rules(rules)
        job = self.run_job(body())
        self.assertEqual(job["state"], "succeeded", job)
        return job["result"]["services"]["chat"]

    def test_au_repos(self):
        r = self.chat(containers(), app_logs('Application startup complete.\nShutting down\n'))
        self.assertEqual(r, {"state": "stopped", "phase": None, "since": None, "error": None})

    def test_attente_d_un_gpu(self):
        r = self.chat(containers(("ta-A1", "chat", "Pending")), app_logs(""))
        self.assertEqual((r["state"], r["since"]), ("pending", None))

    def test_phases_du_demarrage(self):
        for text, phase in (("", "boot"), ("Fetching 12 files\n", "download"),
                            ("Fetching 12 files\nLoading safetensors checkpoint shards: 50%\n", "load")):
            with self.subTest(phase=phase):
                r = self.chat(app_logs(text, "ta-A1"), containers(("ta-A1", "chat", ago(60))), app_logs(""))
                self.assertEqual((r["state"], r["phase"], r["error"]), ("starting", phase, None))
                self.assertIsNotNone(datetime.fromisoformat(r["since"]).tzinfo)

    def test_pret(self):
        for text in ("INFO: Application startup complete.\n", 'INFO: "POST /v1/chat/completions HTTP/1.1" 200 OK\n'):
            with self.subTest(text=text):
                r = self.chat(app_logs(text, "ta-A1"), containers(("ta-A1", "chat", ago(60))))
                self.assertEqual(r["state"], "ready")

    def test_l_ancien_conteneur_pret_ne_compte_pas(self):
        r = self.chat(app_logs("", "ta-B2"), containers(("ta-B2", "chat", ago(20))),
                      app_logs("Application startup complete.\n"))
        self.assertEqual((r["state"], r["phase"], r["error"]), ("starting", "boot", None))

    def test_plantage_au_demarrage(self):
        for text, code in (("torch.OutOfMemoryError: CUDA out of memory.\nEngine core initialization failed.", "gpu_memory"),
                           ("RevisionNotFoundError: 404", "model_files"),
                           ("RuntimeError: Engine core initialization failed.", "engine_failed")):
            with self.subTest(code=code):
                r = self.chat(containers(), app_logs(text))
                self.assertEqual((r["state"], r["error"]), ("crashed", code))

    def test_relance_apres_un_plantage(self):
        r = self.chat(app_logs("", "ta-B2"), containers(("ta-B2", "chat", ago(20))),
                      app_logs("CUDA out of memory\n"))
        self.assertEqual((r["state"], r["error"]), ("starting", "gpu_memory"))

    def test_plantage_ancien_suivi_d_un_demarrage_reussi(self):
        r = self.chat(containers(), app_logs("CUDA out of memory\nApplication startup complete.\n"))
        self.assertEqual((r["state"], r["error"]), ("stopped", None))

    def test_conteneur_vivant_au_dela_du_delai_de_demarrage(self):
        r = self.chat(app_logs("rien de connu\n", "ta-A1"), containers(("ta-A1", "chat", ago(1200))))
        self.assertEqual(r["state"], "ready")

    def test_journaux_illisibles(self):
        r = self.chat(containers(), app_logs("", rc=1))
        self.assertEqual(r["state"], "unknown")

    def test_sorte_sans_signe_de_pret(self):
        self.set_rules([containers(("ta-D1", "dessin", ago(60)))])
        services = self.run_job(body(DEF_THREE))["result"]["services"]
        self.assertEqual({n: s["state"] for n, s in services.items()},
                         {"chat": "stopped", "lecture": "stopped", "dessin": "running"})

    def test_contenu_des_journaux_ni_rendu_ni_journalise(self):
        self.chat(app_logs(SECRET_LINE, "ta-A1"), containers(("ta-A1", "chat", ago(60))), app_logs(SECRET_LINE))
        self.assertNotIn("contenu privé", self.all_logs() + "".join(self.responses))

    def test_lecture_seule(self):
        self.chat(containers(), app_logs(""))
        self.assertEqual({tuple(a[:2]) for a in self.modal_args()}, {("container", "list"), ("app", "logs")})

    def test_echecs(self):
        for rule, code in (({"rc": 1, "stderr": "AuthError: invalid token"}, "credential_refused"),
                           ({"rc": 1, "stderr": "ConnectionError"}, "modal_unavailable"),
                           ({"stdout": "pas du json"}, "modal_unavailable")):
            with self.subTest(code=code):
                self.set_rules([{"match": ["container", "list"], **rule}])
                self.assertEqual(self.run_job(body())["error_code"], code)

    def test_environnement_obligatoire(self):
        b = body()
        del b["environment"]
        self.assertEqual(self.request("POST", "/jobs", b), (400, {"code": "invalid", "field": "environment"}))

    def test_un_build_en_cours_ne_bloque_pas_l_etat(self):
        started, release = os.path.join(self.tmp, "started"), os.path.join(self.tmp, "release")
        self.set_rules([{"match": ["deploy"], "touch": started, "wait_for": release}, containers()])
        build = self.submit({"op": "build", "token": TOKEN, "environment": ENV, "definition": DEF_ONE})
        self.wait_file(started)
        self.assertEqual(self.run_job(body())["state"], "succeeded")
        self.assertEqual(self.request("GET", f"/jobs/{build}")[1]["state"], "running")
        open(release, "w").close()
        self.assertEqual(self.wait(build)["state"], "succeeded")
