"""Gabarits Modal : impossibles à exécuter sans Modal, vérifiés par compilation, AST, et import
avec un faux module `modal` qui enregistre ce que le gabarit déclare."""
import ast
import os
import sys
import types
import unittest
from unittest import mock

from runner.catalogue import load_catalogue, service_env

from .helpers import MODAL_ROOT

KINDS = {"chat": "qwen3-4b-instruct", "ocr": "deepseek-ocr", "image": "sdxl-turbo"}
FIXED = {"min_containers": 0, "max_containers": 1, "scaledown_window": 120,
         "startup_timeout": 600, "port": 8000}
HEAVY = {"vllm", "torch", "diffusers", "transformers", "fastapi", "uvicorn", "PIL", "pypdfium2",
         "starlette"}
LAB_KEYS = {"LAB_SERVICE", "LAB_MODEL_ID", "LAB_HF_REPO", "LAB_HF_REVISION", "LAB_GPU",
            "LAB_TOOL_CALL_PARSER", "LAB_MAX_MODEL_LEN"}


def source(kind):
    with open(os.path.join(MODAL_ROOT, "kinds", kind, "app.py"), encoding="utf-8") as f:
        return f.read()


class FakeModal:
    """Faux module `modal` : enregistre App, Image (chaîne), Volume et décorateur server."""

    def __init__(self):
        self.record = {"images": []}
        rec = self.record
        mod = types.ModuleType("modal")

        class Image:
            def __init__(self, origin):
                self.steps = [origin]
                rec["images"].append(self)

            @classmethod
            def from_registry(cls, *a, **k):
                return cls(("from_registry", a, k))

            @classmethod
            def debian_slim(cls, *a, **k):
                return cls(("debian_slim", a, k))

            def __getattr__(self, name):
                def step(*a, **k):
                    self.steps.append((name, a, k))
                    return self
                return step

            def env_vars(self):
                out = {}
                for s in self.steps:
                    if s[0] == "env":
                        out.update(s[1][0])
                return out

            def packages(self):
                return [p for s in self.steps if s[0] in ("uv_pip_install", "pip_install")
                        for p in s[1]]

        class Volume:
            @staticmethod
            def from_name(name, **k):
                rec["volume"] = (name, k)
                return ("volume", name)

        class App:
            def __init__(self, name, **k):
                rec["app"] = name

            def server(self, **kwargs):
                rec["server"] = kwargs

                def deco(cls):
                    rec["server_cls"] = cls
                    return cls
                return deco

        mod.Image, mod.Volume, mod.App = Image, Volume, App
        mod.enter = lambda **k: (lambda f: f)
        mod.exit = lambda **k: (lambda f: f)
        self.module = mod


class TemplateTests(unittest.TestCase):
    def test_compile_et_ast(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                src = source(kind)
                compile(src, f"{kind}/app.py", "exec")
                tree = ast.parse(src)
                # Aucun import lourd au niveau du module.
                top = set()
                for node in tree.body:
                    if isinstance(node, ast.Import):
                        top |= {a.name.split(".")[0] for a in node.names}
                    elif isinstance(node, ast.ImportFrom):
                        top.add((node.module or "").split(".")[0])
                self.assertEqual(top & HEAVY, set())
                self.assertIn("modal", top)
                # Aucun mot-clé unauthenticated, où que ce soit.
                for node in ast.walk(tree):
                    if isinstance(node, ast.keyword):
                        self.assertNotEqual(node.arg, "unauthenticated")
                # La classe Server porte @app.server(...) aux valeurs fixes.
                cls = [n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Server"]
                self.assertEqual(len(cls), 1)
                decos = [d for d in cls[0].decorator_list
                         if isinstance(d, ast.Call) and getattr(d.func, "attr", "") == "server"]
                self.assertEqual(len(decos), 1)
                kws = {k.arg: k.value for k in decos[0].keywords}
                for k, v in FIXED.items():
                    self.assertIsInstance(kws[k], ast.Constant, k)
                    self.assertEqual(kws[k].value, v, k)
                self.assertNotIn("name", kws)   # nom = nom de classe « Server » (geturl.py)
                self.assertIn('modal.App(os.environ["LAB_SERVICE"])', src)
                self.assertIn('Volume.from_name("lab-hf-cache", create_if_missing=True)', src)

    def test_geturl_cherche_server(self):
        with open(os.path.join(MODAL_ROOT, "runner", "geturl.py"), encoding="utf-8") as f:
            src = f.read()
        compile(src, "geturl.py", "exec")
        self.assertIn('modal.Server.from_name(service, "Server", environment_name=env)', src)

    def _import(self, kind, env):
        fake = FakeModal()
        with mock.patch.dict(sys.modules, {"modal": fake.module}), \
                mock.patch.dict(os.environ, env, clear=False):
            ns = {"__name__": f"lab_template_{kind}"}
            exec(compile(source(kind), f"{kind}/app.py", "exec"), ns)
        return fake.record, ns

    def test_import_avec_faux_modal(self):
        cat = load_catalogue(os.path.join(MODAL_ROOT, "catalogue.json"))
        for kind, model in KINDS.items():
            with self.subTest(kind=kind):
                env = service_env({"name": "svc-" + kind, "kind": kind, "model": model}, cat)
                rec, ns = self._import(kind, env)
                self.assertEqual(rec["app"], "svc-" + kind)
                self.assertEqual(rec["volume"], ("lab-hf-cache", {"create_if_missing": True}))
                srv = rec["server"]
                for k, v in FIXED.items():
                    self.assertEqual(srv[k], v)
                self.assertNotIn("unauthenticated", srv)
                self.assertEqual(srv["gpu"], "L4")
                self.assertEqual(rec["server_cls"].__name__, "Server")
                # Les LAB_* sont recopiées dans l'image du serveur (relues dans le conteneur).
                img_env = srv["image"].env_vars()
                for k in LAB_KEYS:
                    self.assertEqual(img_env[k], env[k], k)
                # Toute version épinglée.
                for p in srv["image"].packages():
                    self.assertRegex(p, r"^[A-Za-z0-9_.\-\[\]]+==[0-9][0-9A-Za-z.+-]*$")

    def test_gpu_cpu_donne_none(self):
        cat = load_catalogue(os.path.join(MODAL_ROOT, "catalogue.json"))
        env = service_env({"name": "img", "kind": "image", "model": "sdxl-turbo"}, cat)
        rec, _ = self._import("image", {**env, "LAB_GPU": "cpu"})
        self.assertIsNone(rec["server"]["gpu"])

    def test_parametre_hors_forme_refuse(self):
        cat = load_catalogue(os.path.join(MODAL_ROOT, "catalogue.json"))
        env = service_env({"name": "c", "kind": "chat", "model": "qwen3-4b-instruct"}, cat)
        with self.assertRaises(ValueError):
            self._import("chat", {**env, "LAB_TOOL_CALL_PARSER": "hermes --trust-remote-code"})

    def test_commande_vllm_chat(self):
        cat = load_catalogue(os.path.join(MODAL_ROOT, "catalogue.json"))
        env = service_env({"name": "chat", "kind": "chat", "model": "qwen3-4b-instruct"}, cat)
        rec, _ = self._import("chat", env)
        server = rec["server_cls"]()
        with mock.patch("subprocess.Popen") as popen, mock.patch.dict(os.environ, env):
            server.start()
        cmd = popen.call_args[0][0]
        m = cat["models"]["qwen3-4b-instruct"]
        self.assertEqual(cmd, [
            "vllm", "serve", m["hf_repo"], "--revision", m["revision"],
            "--served-model-name", "qwen3-4b-instruct",
            "--enable-auto-tool-choice", "--tool-call-parser", "hermes",
            "--max-model-len", "32768", "--enforce-eager", "--host", "0.0.0.0", "--port", "8000"])


    # ── Contrat v4 (I3) : champ `model` de /v1/chat/completions ─────────────────────────────
    # vLLM ne tourne pas ici : on vérifie ce que le gabarit lui transmet, d'après le
    # comportement lu dans vLLM 0.21.0 — `OpenAIServing._is_model_supported` : modèle absent ⇒
    # accepté ; `VLLM_SKIP_MODEL_NAME_VALIDATION` ⇒ toute valeur acceptée ; sinon seul le
    # `--served-model-name` l'est.
    def _chat(self):
        cat = load_catalogue(os.path.join(MODAL_ROOT, "catalogue.json"))
        env = service_env({"name": "chat", "kind": "chat", "model": "qwen3-4b-instruct"}, cat)
        rec, _ = self._import("chat", env)
        server = rec["server_cls"]()
        with mock.patch("subprocess.Popen") as popen, mock.patch.dict(os.environ, env):
            server.start()
        image_env = {}
        for img in rec["images"]:
            image_env.update(img.env_vars())
        return popen.call_args[0][0], image_env

    def test_chat_avec_model_du_catalogue(self):
        cmd, _ = self._chat()
        i = cmd.index("--served-model-name")
        # Exactement l'identifiant du catalogue, et lui seul (c'est ce qu'envoie l'espace, I6).
        self.assertEqual(cmd[i + 1], "qwen3-4b-instruct")
        self.assertTrue(cmd[i + 2].startswith("--"))

    def test_chat_sans_model_ou_autre_valeur(self):
        _, image_env = self._chat()
        self.assertEqual(image_env.get("VLLM_SKIP_MODEL_NAME_VALIDATION"), "1")

    def test_chat_outils_actives(self):
        cmd, _ = self._chat()
        self.assertIn("--enable-auto-tool-choice", cmd)
        self.assertEqual(cmd[cmd.index("--tool-call-parser") + 1], "hermes")
