"""Sûreté : le jeton ne sort jamais (argv, /proc, journal, réponses), environnement construit de zéro."""
import glob
import unittest
import os

from runner.modalcli import SECRET_MARK, scrub

from .helpers import (DEF_THREE, KEY, NEW_KEY_ID, NEW_KEY_SECRET, TOKEN, TOKEN_ID, TOKEN_SECRET,
                      Bench)

ENV = "lab-mon-app"
ALLOWED_ENV = {"PATH", "HOME", "LANG", "PYTHONDONTWRITEBYTECODE", "MODAL_TOKEN_ID",
               "MODAL_TOKEN_SECRET", "LC_CTYPE"}


class SecurityTests(Bench):
    def _build(self):
        return {"op": "build", "token": TOKEN, "environment": ENV, "definition": DEF_THREE,
                "key_id": "wk-OLDKEY1"}

    def test_jeton_absent_argv_journal_reponses(self):
        self.set_rules([{"match": ["deploy"], "stdout": f"token {TOKEN_ID} {TOKEN_SECRET}\n",
                         "stderr": "ak-AUTRE as-AUTRE wk-AUTRE ws-AUTRE\n"},
                        {"match": ["workspace", "proxy-tokens", "allow"],
                         "stdout": f"allowed {NEW_KEY_SECRET}\n"}])
        job = self.run_job(self._build())
        self.assertEqual(job["state"], "succeeded", job)
        self.run_job({"op": "check", "token": TOKEN})
        self.run_job({"op": "billing", "token": TOKEN})
        for c in self.calls():
            for a in c["argv"]:
                self.assertNotIn(TOKEN_ID, a)
                self.assertNotIn(TOKEN_SECRET, a)
            self.assertEqual(c["env"]["MODAL_TOKEN_ID"], TOKEN_ID)
            self.assertEqual(c["env"]["MODAL_TOKEN_SECRET"], TOKEN_SECRET)
        logs = self.all_logs()
        self.assertIn("step=deploy:chat", logs)
        self.assertIn(SECRET_MARK, logs)
        for secret in (TOKEN_ID, TOKEN_SECRET, NEW_KEY_SECRET, NEW_KEY_ID, "ak-AUTRE", "as-AUTRE",
                       "wk-AUTRE", "ws-AUTRE", "wk-OLDKEY1", KEY):
            self.assertNotIn(secret, logs, secret)
        # Les réponses ne portent jamais le jeton du compte ni la sortie de modal.
        for text in self.responses:
            self.assertNotIn(TOKEN_ID, text)
            self.assertNotIn(TOKEN_SECRET, text)
            self.assertNotIn("AUTRE", text)
            self.assertNotIn("deployed", text)

    def test_environnement_construit_de_zero(self):
        self.run_job(self._build())
        calls = self.calls()
        self.assertTrue(calls)
        homes = set()
        for c in calls:
            env = c["env"]
            self.assertNotIn("OAUTH_HUB_RUNNER_KEY", env)
            extra = {k for k in env if not k.startswith("LAB_")} - ALLOWED_ENV
            self.assertEqual(extra, set(), c["args"])
            self.assertTrue(env["HOME"].startswith(self.jobtmp + os.sep))
            self.assertEqual(c["cwd"], env["HOME"])
            homes.add(env["HOME"])
        self.assertEqual(len(homes), 1)               # un HOME par job…
        self.assertFalse(os.path.exists(homes.pop()))  # … supprimé à la fin
        self.assertEqual(os.listdir(self.jobtmp), [])

    def test_proc_cmdline_pendant_execution(self):
        """Équivalent de `ps` : pendant qu'un faux `modal deploy` tourne, aucun processus de la
        machine ne porte le jeton dans sa ligne de commande, et la clé de l'exécuteur n'est pas dans
        l'environnement du sous-processus."""
        started = os.path.join(self.tmp, "started")
        release = os.path.join(self.tmp, "release")
        self.set_rules([{"match": ["deploy"], "touch": started, "wait_for": release}])
        jid = self.submit(self._build())
        self.wait_file(started)
        with open(started) as f:
            pid = int(f.read())
        seen = 0
        for path in glob.glob("/proc/[0-9]*/cmdline"):
            try:
                with open(path, "rb") as f:
                    cmd = f.read()
            except OSError:
                continue
            seen += 1
            self.assertNotIn(TOKEN_ID.encode(), cmd, path)
            self.assertNotIn(TOKEN_SECRET.encode(), cmd, path)
        self.assertGreater(seen, 1)
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            self.assertIn(b"deploy", f.read())
        with open(f"/proc/{pid}/environ", "rb") as f:
            environ = f.read().split(b"\0")
        self.assertFalse(any(e.startswith(b"OAUTH_HUB_RUNNER_KEY=") for e in environ))
        self.assertIn(b"MODAL_TOKEN_ID=" + TOKEN_ID.encode(), environ)
        open(release, "w").close()
        self.assertEqual(self.wait(jid)["state"], "succeeded")

    def test_jeton_oublie_apres_le_job(self):
        jid = self.submit({"op": "check", "token": TOKEN})
        self.wait(jid)
        job = self.httpd.queue._jobs[jid]
        self.assertIsNone(job.payload)


class ScrubTests(unittest.TestCase):
    def test_prefixes_et_valeurs_exactes(self):
        text = "a ak-Abc123 b as-XyZ_9 c wk-1 d ws-zz e valeur-secrete f lab-mon-app task-x"
        out = scrub(text, {"valeur-secrete"})
        for s in ("ak-Abc123", "as-XyZ_9", "wk-1", "ws-zz", "valeur-secrete"):
            self.assertNotIn(s, out)
        self.assertEqual(out.count(SECRET_MARK), 5)
        self.assertIn("lab-mon-app", out)
        self.assertIn("task-x", out)
