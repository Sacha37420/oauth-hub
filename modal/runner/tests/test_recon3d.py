"""Sorte `recon3d` (contrat atelier-3d-modal v3) : catalogue (I1), variables et délai (I2), gabarit
et API (I3). Aucun appel à Modal : faux module `modal`, faux stockage, faux outils.

Les essais de l'API demandent `fastapi` et `httpx` (absents de l'image de l'exécuteur) : ils sont
sautés sans eux. Les jouer dans un conteneur jetable (voir README « Essais »)."""
import ast
import copy
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from runner.catalogue import (CatalogueError, InvalidDefinition, load_catalogue, service_env,
                               validate_catalogue, validate_definition)
from runner.modalcli import Settings

from .helpers import NEW_KEY_ID, TOKEN, MODAL_ROOT, Bench

CAT_PATH = os.path.join(MODAL_ROOT, "catalogue.json")
APP_PATH = os.path.join(MODAL_ROOT, "kinds", "recon3d", "app.py")
MODEL = "colmap4-aliked40-openmvs-cu128-l4"
I1 = {
    "kind": "recon3d",
    "gpu": "L4",
    "cuda_base": "nvidia/cuda:12.8.1-cudnn-devel-ubuntu24.04@sha256:"
                 "24c8e3581ea6330038b0d374920721983312627f8adbfcf390bdb4b399d280ed",
    "colmap": "4.2.1",
    "openmvs": "v2.4.0",
    "license": "bsd-3-clause (COLMAP, ALIKED), apache-2.0 (LightGlue), agpl-3.0 (OpenMVS)",
    "label": "Reconstruction photo → maillage texturé (COLMAP 4 + OpenMVS, GPU L4)",
}
I2_KEYS = {"LAB_SERVICE", "LAB_MODEL_ID", "LAB_GPU", "LAB_CUDA_BASE", "LAB_COLMAP", "LAB_OPENMVS"}
HEAVY = {"vllm", "torch", "diffusers", "transformers", "fastapi", "uvicorn", "PIL", "pypdfium2",
         "starlette", "httpx"}
DEF_RECON = {"version": 1, "provider": "modal", "title": "Atelier 3D",
             "services": [{"name": "recon3d", "kind": "recon3d", "model": MODEL}]}


def lab_env():
    return service_env({"name": "recon3d", "kind": "recon3d", "model": MODEL},
                       load_catalogue(CAT_PATH))


# ════════════════════════════════════════════════════════════════════════════ I1 — catalogue

class CatalogueRecon3dTests(unittest.TestCase):
    def setUp(self):
        with open(CAT_PATH, encoding="utf-8") as f:
            self.raw = json.load(f)

    def test_entree_exacte_du_contrat(self):
        self.assertEqual(self.raw["models"][MODEL], I1)
        load_catalogue(CAT_PATH)

    def _bad(self, mutate):
        data = copy.deepcopy(self.raw)
        mutate(data["models"][MODEL])
        with self.assertRaises(CatalogueError):
            validate_catalogue(data)

    def test_champ_en_trop_refuse(self):
        for extra in ({"hf_repo": "o/m"}, {"revision": "0" * 40}, {"size_b": 1},
                      {"tool_call_parser": "hermes"}, {"max_model_len": 4096}, {"autre": 1}):
            with self.subTest(extra=extra):
                self._bad(lambda m: m.update(extra))

    def test_champ_manquant_refuse(self):
        for field in I1:
            if field == "kind":
                continue
            with self.subTest(field=field):
                self._bad(lambda m: m.pop(field))

    def test_valeurs_hors_forme_refusees(self):
        bad = {
            "gpu": ["cpu", "H100", None],
            "cuda_base": ["nvidia/cuda:12.6.3-devel-ubuntu24.04",                 # sans empreinte
                          "nvidia/cuda:12.6.3@sha256:" + "0" * 63,
                          "nvidia/cuda:12.6.3@sha256:" + "G" * 64,
                          "evil/cuda:12.6.3@sha256:" + "0" * 64,
                          "nvidia/cuda:Latest@sha256:" + "0" * 64, 12],
            "colmap": ["3.11", "v3.11.1", "3.11.1-rc", "3.11.1; rm -rf /", 3],
            "openmvs": ["2.3.0", "v2.3", "v2.3.0 && x", "main"],
            "license": ["", "x" * 81],
            "label": ["", "   "],
        }
        for field, values in bad.items():
            for v in values:
                with self.subTest(field=field, value=v):
                    self._bad(lambda m: m.update({field: v}))

    def test_autres_sortes_inchangees(self):
        # Une entrée chat déguisée en recon3d, ou l'inverse, reste refusée.
        self._bad(lambda m: m.update(kind="chat"))
        data = copy.deepcopy(self.raw)
        q = data["models"]["qwen3-4b-instruct"]
        q.update(cuda_base=I1["cuda_base"])
        with self.assertRaises(CatalogueError):
            validate_catalogue(data)

    def test_definition_i4(self):
        cat = load_catalogue(CAT_PATH)
        self.assertEqual(validate_definition(DEF_RECON, cat), DEF_RECON["services"])
        with self.assertRaises(InvalidDefinition):
            validate_definition({**DEF_RECON, "services": [
                {"name": "recon3d", "kind": "chat", "model": MODEL}]}, cat)


# ════════════════════════════════════════════════════════════════════════════ I2 — variables, délai

class VariablesEtDelaiTests(unittest.TestCase):
    def test_service_env_exactement_i2(self):
        env = lab_env()
        self.assertEqual(env, {
            "LAB_SERVICE": "recon3d", "LAB_MODEL_ID": MODEL, "LAB_GPU": "L4",
            "LAB_CUDA_BASE": I1["cuda_base"], "LAB_COLMAP": "4.2.1", "LAB_OPENMVS": "v2.4.0"})

    def test_delais_par_sorte(self):
        s = Settings(root=MODAL_ROOT)
        self.assertEqual(s.deploy_timeout_for("recon3d"), 5400)
        for kind in ("chat", "ocr", "image"):
            self.assertEqual(s.deploy_timeout_for(kind), 1200)


class BuildRecon3dTests(Bench):
    # Délais réduits pour l'essai : 1 s pour les autres sortes, 6 s pour recon3d.
    settings_overrides = {"deploy_timeout": 1, "kind_deploy_timeouts": {"recon3d": 6}}

    def _body(self, definition):
        return {"op": "build", "token": TOKEN, "environment": "lab-atelier-3d",
                "definition": definition}

    def test_build_recon3d_variables_et_delai_propre(self):
        self.set_rules([{"match": ["deploy"], "sleep": 2},
                        {"match": ["geturl", "recon3d"], "stdout": "https://ws--recon3d-server.modal.run\n"}])
        job = self.run_job(self._body(DEF_RECON), timeout=30)
        self.assertEqual(job["state"], "succeeded", job)
        self.assertEqual(job["result"]["endpoints"], {"recon3d": "https://ws--recon3d-server.modal.run"})
        self.assertEqual(job["result"]["key_id"], NEW_KEY_ID)
        deploys = [c for c in self.calls() if c["prog"] == "modal" and c["args"][0] == "deploy"]
        self.assertEqual(len(deploys), 1)
        self.assertEqual(deploys[0]["args"], ["deploy", "-e", "lab-atelier-3d", APP_PATH])
        lab = {k: v for k, v in deploys[0]["env"].items() if k.startswith("LAB_")}
        self.assertEqual(lab, lab_env())
        self.assertEqual(set(lab), I2_KEYS)

    def test_build_chat_garde_son_delai(self):
        self.set_rules([{"match": ["deploy"], "sleep": 2}])
        job = self.run_job(self._body({"version": 1, "provider": "modal", "services": [
            {"name": "chat", "kind": "chat", "model": "qwen3-4b-instruct"}]}), timeout=30)
        self.assertEqual((job["error_code"], job["step"]), ("timeout", "deploy:chat"))


# ════════════════════════════════════════════════════════════════════════════ gabarit

class FakeModal:
    def __init__(self):
        self.record = {"images": [], "functions": {}, "classes": {}, "volumes": [], "dicts": []}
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
                return [p for s in self.steps if s[0] in ("uv_pip_install", "pip_install") for p in s[1]]

            def commands(self):
                return [c for s in self.steps if s[0] == "run_commands" for c in s[1]]

        class Volume:
            @staticmethod
            def from_name(name, **k):
                rec["volumes"].append((name, k))
                return ("volume", name)

        class Dict:
            @staticmethod
            def from_name(name, **k):
                rec["dicts"].append((name, k))
                return ("dict", name)

        class App:
            def __init__(self, name, **k):
                rec["app"] = name

            def server(self, **kwargs):
                rec["server"] = kwargs

                def deco(cls):
                    rec["server_cls"] = cls
                    return cls
                return deco

            def function(self, **kwargs):
                def deco(fn):
                    rec["functions"][fn.__name__] = kwargs
                    return fn
                return deco

            def cls(self, **kwargs):
                def deco(c):
                    rec["classes"][c.__name__] = (kwargs, c)
                    return c
                return deco

        mod.Image, mod.Volume, mod.Dict, mod.App = Image, Volume, Dict, App
        mod.method = lambda **k: (lambda f: f)
        mod.enter = lambda **k: (lambda f: f)
        mod.exit = lambda **k: (lambda f: f)
        self.module = mod


def load_template(env):
    fake = FakeModal()
    with mock.patch.dict(sys.modules, {"modal": fake.module}), \
            mock.patch.dict(os.environ, env, clear=False):
        ns = {"__name__": "lab_template_recon3d"}
        with open(APP_PATH, encoding="utf-8") as f:
            exec(compile(f.read(), "recon3d/app.py", "exec"), ns)
    return fake.record, ns


class GabaritTests(unittest.TestCase):
    def test_ast(self):
        with open(APP_PATH, encoding="utf-8") as f:
            src = f.read()
        tree = ast.parse(src)
        top = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                top |= {a.name.split(".")[0] for a in node.names}
            elif isinstance(node, ast.ImportFrom):
                top.add((node.module or "").split(".")[0])
        self.assertEqual(top, {"os", "re", "modal"})
        for node in ast.walk(tree):
            if isinstance(node, ast.keyword):
                self.assertNotEqual(node.arg, "unauthenticated")
        cls = [n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Server"]
        self.assertEqual(len(cls), 1)
        decos = [d for d in cls[0].decorator_list
                 if isinstance(d, ast.Call) and getattr(d.func, "attr", "") == "server"]
        self.assertEqual(len(decos), 1)
        self.assertNotIn("name", {k.arg for k in decos[0].keywords})
        self.assertIn('modal.App(os.environ["LAB_SERVICE"])', src)

    def test_import_et_declarations(self):
        env = lab_env()
        rec, ns = load_template(env)
        self.assertEqual(rec["app"], "recon3d")
        srv = rec["server"]
        for k, v in {"min_containers": 0, "max_containers": 1, "scaledown_window": 120,
                     "port": 8000}.items():
            self.assertEqual(srv[k], v, k)
        self.assertNotIn("gpu", srv)                 # serveur sur processeur
        self.assertNotIn("unauthenticated", srv)
        self.assertEqual(rec["server_cls"].__name__, "Server")
        self.assertEqual(rec["functions"], {})
        fn, cls = rec["classes"]["Recon"]
        self.assertEqual({k: fn[k] for k in ("gpu", "cpu", "memory", "timeout", "min_containers",
                                             "max_containers", "scaledown_window")},
                         {"gpu": "L4", "cpu": 4, "memory": 16384, "timeout": 7200, "min_containers": 0,
                          "max_containers": 1, "scaledown_window": 300})
        self.assertTrue(callable(cls.warm) and callable(cls.reconstruct))
        self.assertEqual(fn["volumes"], {"/work": ("volume", "lab-recon3d-work")})
        self.assertEqual(rec["volumes"], [("lab-recon3d-work", {"create_if_missing": True})])
        self.assertEqual(rec["dicts"], [("lab-recon3d-jobs", {"create_if_missing": True})])
        # Les LAB_* d'I2, et elles seules, sont recopiées dans les deux images.
        for img in (srv["image"], fn["image"]):
            self.assertEqual({k: v for k, v in img.env_vars().items() if k.startswith("LAB_")}, env)
            for p in img.packages():
                self.assertRegex(p, r"^[A-Za-z0-9_.\-\[\]]+==[0-9][0-9A-Za-z.+-]*$")
        # Image de calcul : base épinglée du catalogue, versions du catalogue dans la recette.
        origin = fn["image"].steps[0]
        self.assertEqual(origin[0], "from_registry")
        self.assertEqual(origin[1][0], env["LAB_CUDA_BASE"])
        cmds = "\n".join(fn["image"].commands())
        self.assertIn("--branch 4.2.1 --depth 1 https://github.com/colmap/colmap.git", cmds)
        self.assertIn("--branch v2.4.0 --depth 1 https://github.com/cdcseacave/openMVS.git", cmds)
        self.assertEqual(cmds.count("-DCMAKE_CUDA_ARCHITECTURES=89"), 2)
        self.assertIn("-DONNX_ENABLED=ON", cmds)
        self.assertNotIn("libfreeimage", cmds)                # COLMAP 4 lit les images par OpenImageIO
        self.assertEqual(fn["image"].env_vars()["HOME"], "/root")
        # Pilote CUDA absent au build : stub de l'image devel pour OpenMVS seulement.
        steps = fn["image"].commands()
        stub = "-DCUDA_cuda_driver_LIBRARY=/usr/local/cuda/lib64/stubs/libcuda.so"
        self.assertEqual([i for i, c in enumerate(steps) if stub in c], [len(steps) - 2])
        self.assertIn("libjxl-dev", cmds)                     # OpenMVS v2.4.0
        self.assertIn("openMVS.git", steps[-2])
        self.assertIn("readelf", steps[-2])
        # OpenCV 4.6 d'Ubuntu 24.04 n'a pas IMWRITE_JPEGXL_QUALITY (4.11) : remplacé, et l'échec
        # est bruyant si la ligne disparaît en amont (grep avant sed).
        omvs = steps[-2]
        self.assertLess(omvs.index("grep -q 'cv::IMWRITE_JPEGXL_QUALITY'"),
                        omvs.index("s/cv::IMWRITE_JPEGXL_QUALITY/cv::IMWRITE_JPEG_QUALITY/"))
        self.assertLess(omvs.index("IMWRITE_JPEG_QUALITY/"), omvs.index("cmake --build"))
        # Modèles ONNX : chacun téléchargé dans le cache de COLMAP et vérifié par son empreinte.
        models = [c for c in steps if "sha256sum -c" in c]
        self.assertEqual(len(models), 2)
        for name, sha in ns["COLMAP_MODELS"]:
            self.assertRegex(sha, r"^[0-9a-f]{64}$")
            self.assertIn(f"-o /root/.cache/colmap/{sha}-{name} "
                          f"https://github.com/colmap/colmap/releases/download/3.13.0/{name}", models[0])
            self.assertIn(f"echo '{sha}  /root/.cache/colmap/{sha}-{name}' | sha256sum -c -", models[0])
        # Vocabulaire ALIKED : dernière couche, à part de la compilation (cache des couches
        # précédentes gardé), vérifié par son empreinte, désigné par le chemin que lit le calcul.
        runs = [st for st in fn["image"].steps if st[0] == "run_commands"]
        self.assertEqual(len(runs), 2)
        self.assertEqual(runs[1][1], (ns["_FETCH_VOCAB"],))
        name, sha = ns["COLMAP_VOCAB"]
        self.assertEqual(name, "vocab_tree_faiss_flickr100K_words64K_aliked_n16rot.bin")
        self.assertEqual(ns["COLMAP_VOCAB_PATH"], f"/root/.cache/colmap/{sha}-{name}")
        self.assertIn(f"https://github.com/colmap/colmap/releases/download/3.13.0/{name}", steps[-1])
        self.assertIn(f"echo '{sha}  /root/.cache/colmap/{sha}-{name}' | sha256sum -c -", steps[-1])

    def test_lab_hors_forme_refuse(self):
        env = lab_env()
        for k, v in (("LAB_GPU", "cpu"), ("LAB_GPU", "H100"), ("LAB_COLMAP", "3.11.1"),
                     ("LAB_CUDA_BASE", "nvidia/cuda:12.6.3-devel-ubuntu24.04"),
                     ("LAB_COLMAP", "3.11.1;id"), ("LAB_OPENMVS", "2.3.0"),
                     ("LAB_SERVICE", "Recon"), ("LAB_MODEL_ID", "../x")):
            with self.subTest(**{k: v}), self.assertRaises(ValueError):
                load_template({**env, k: v})

    def test_lab_manquante_refuse(self):
        env = lab_env()
        for k in I2_KEYS:
            with self.subTest(absente=k):
                with mock.patch.dict(os.environ, {}, clear=False):
                    os.environ.pop(k, None)
                    rest = {kk: vv for kk, vv in env.items() if kk != k}
                    with self.assertRaises(KeyError):
                        load_template(rest)


# ════════════════════════════════════════════════════════════════════════════ calcul (outils simulés)

class FakeTools:
    """Faux COLMAP/OpenMVS : écrivent les fichiers attendus dans les dossiers donnés."""

    def __init__(self, fail_at=None, models=(("0", 4), ("1", 7)), extra_dense=()):
        self.calls, self.fail_at, self.models, self.extra_dense = [], fail_at, models, extra_dense

    def __call__(self, argv):
        argv = [str(a) for a in argv]
        self.calls.append(argv)
        tool = argv[0] if argv[0] != "colmap" else argv[1]
        if tool == self.fail_at:
            return 1, "ligne\n" * 10 + "X" * 3000 + "\nFIN"
        if argv[0] == "nvidia-smi":
            return 0, "NVIDIA L4\n"
        if tool in ("mapper", "global_mapper"):
            out = Path(argv[argv.index("--output_path") + 1])
            for name, _ in self.models:
                (out / name).mkdir()
        elif tool == "model_analyzer":
            name = Path(argv[argv.index("--path") + 1]).name
            return 0, f"Registered images: {dict(self.models)[name]}\n"
        elif tool == "model_converter":
            out = Path(argv[argv.index("--output_path") + 1])
            for n in ("cameras.txt", "images.txt", "points3D.txt"):
                (out / n).write_text(n)
        elif tool == "TextureMesh":
            dense = Path(argv[argv.index("-w") + 1])
            for n in ("scene_dense_texture.ply", "scene_dense_texture0.png",
                      "scene_dense_texture12.jpg", *self.extra_dense):
                (dense / n).write_bytes(b"x" * 10)
        return 0, "ok\n"


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.rec, self.ns = load_template(lab_env())
        self.tmp = tempfile.mkdtemp(prefix="recon3d-test-")
        self.job_dir = Path(self.tmp) / "jobs" / ("a" * 32)
        (self.job_dir / "inputs").mkdir(parents=True)
        for n in ("p1.jpg", "p2.jpg", "p3.png"):
            (self.job_dir / "inputs" / n).write_bytes(b"img")
        (self.job_dir / "inputs" / "evil.sh").write_text("x")
        os.symlink("/etc/passwd", self.job_dir / "inputs" / "lien.jpg")
        self.scratch = Path(self.tmp) / "scratch"
        self.state = {}
        self.updates = []

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def update(self, **changes):
        self.updates.append(changes)
        self.state.update(changes)
        return dict(self.state)

    def run_pipeline(self, tools, bench=None):
        return self.ns["run_pipeline"]("a" * 32, 8192, self.job_dir, self.scratch, self.update, run=tools,
                                       bench=bench)

    def test_reussite(self):
        tools = FakeTools(extra_dense=("evil.sh", "scene_dense_texture.ply.bak", "scene_dense.mvs"))
        res = self.run_pipeline(tools)
        names = sorted(o["name"] for o in res["outputs"])
        self.assertEqual(names, ["cameras.txt", "images.txt", "scene_dense_texture.ply",
                                 "scene_dense_texture0.png", "scene_dense_texture12.jpg"])
        self.assertEqual(sorted(p.name for p in (self.job_dir / "outputs").iterdir()), names)
        self.assertEqual(res["registered"], 7)
        self.assertEqual(list(res["timings_s"]), list(self.ns["STEPS"]))
        self.assertEqual(self.state["gpu"], "NVIDIA L4")
        # Photos copiées : la liste fermée seulement, jamais le lien.
        self.assertEqual(sorted(p.name for p in (self.scratch / "images").iterdir()),
                         ["p1.jpg", "p2.jpg", "p3.png"])
        # Sans réglages d'essai : le calcul retenu au lot C (ALIKED + LightGlue sur GPU, paires par
        # vocabulaire visuel, cartographe incrémental, densification CPU niveau 1 / 8 vues).
        cmds = {c[1] if c[0] == "colmap" else c[0]: c for c in tools.calls}
        fe = cmds["feature_extractor"]
        self.assertEqual(fe[fe.index("--FeatureExtraction.use_gpu") + 1], "1")
        self.assertEqual(fe[fe.index("--FeatureExtraction.type") + 1], "ALIKED_N16ROT")
        self.assertEqual(fe[fe.index("--AlikedExtraction.max_num_features") + 1], "8192")
        self.assertEqual(fe[fe.index("--ImageReader.camera_model") + 1], "SIMPLE_RADIAL")
        self.assertNotIn("exhaustive_matcher", cmds)
        vm = cmds["vocab_tree_matcher"]
        self.assertEqual(vm[vm.index("--FeatureMatching.use_gpu") + 1], "1")
        self.assertEqual(vm[vm.index("--FeatureMatching.type") + 1], "ALIKED_LIGHTGLUE")
        self.assertEqual(vm[vm.index("--VocabTreeMatching.vocab_tree_path") + 1],
                         self.ns["COLMAP_VOCAB_PATH"])
        self.assertEqual(vm[vm.index("--VocabTreeMatching.num_images") + 1], "40")
        self.assertIn("mapper", cmds)
        self.assertNotIn("global_mapper", cmds)
        self.assertEqual(cmds["DensifyPointCloud"][2:],
                         ["-w", str(self.scratch / "dense"), "--resolution-level", "1",
                          "--number-views", "8", "--cuda-device", "-2"])
        self.assertTrue(cmds["image_undistorter"][cmds["image_undistorter"].index("--input_path") + 1]
                        .endswith("/sparse/1"))
        self.assertEqual(cmds["model_converter"][-2:], ["--output_type", "TXT"])
        steps = [u["step"] for u in self.updates if u.get("step")]
        self.assertEqual(steps, list(self.ns["STEPS"]))

    def test_reglages_d_essai(self):
        bench = self.ns["validate_bench"]({"features": "aliked", "matcher": "lightglue", "mapper": "global",
                                           "pairing": "exhaustive", "resolution_level": 0,
                                           "number_views": 8, "densify_device": "cpu"})
        tools = FakeTools()
        res = self.run_pipeline(tools, bench)
        self.assertEqual(res["registered"], 7)
        cmds = {c[1] if c[0] == "colmap" else c[0]: c for c in tools.calls}
        fe = cmds["feature_extractor"]
        self.assertEqual(fe[fe.index("--FeatureExtraction.type") + 1], "ALIKED_N16ROT")
        self.assertEqual(fe[fe.index("--AlikedExtraction.max_num_features") + 1], "8192")
        self.assertNotIn("--SiftExtraction.max_num_features", fe)
        em = cmds["exhaustive_matcher"]
        self.assertEqual(em[em.index("--FeatureMatching.type") + 1], "ALIKED_LIGHTGLUE")
        # Global : calibration sur une copie de la base, puis global_mapper sur cette copie.
        db = str(self.scratch / "db.db")
        self.assertEqual(cmds["cp"], ["cp", db, db + ".global"])
        self.assertEqual(cmds["view_graph_calibrator"][2:], ["--database_path", db + ".global"])
        gm = cmds["global_mapper"]
        self.assertEqual(gm[gm.index("--database_path") + 1], db + ".global")
        self.assertNotIn("mapper", cmds)
        dp = cmds["DensifyPointCloud"]
        self.assertEqual(dp[dp.index("--resolution-level") + 1], "0")
        self.assertEqual(dp[dp.index("--number-views") + 1], "8")
        self.assertEqual(dp[dp.index("--cuda-device") + 1], "-2")
        self.assertEqual(list(res["timings_s"]), list(self.ns["STEPS"]))

    def test_reglages_d_essai_partiels(self):
        tools = FakeTools()
        self.run_pipeline(tools, self.ns["validate_bench"]({"vocab_num_images": 40,
                                                            "densify_device": "gpu"}))
        cmds = {c[1] if c[0] == "colmap" else c[0]: c for c in tools.calls}
        vm = cmds["vocab_tree_matcher"]
        self.assertEqual(vm[vm.index("--FeatureMatching.type") + 1], "ALIKED_LIGHTGLUE")
        self.assertEqual(vm[vm.index("--VocabTreeMatching.num_images") + 1], "40")
        dp = cmds["DensifyPointCloud"]
        self.assertEqual(dp[dp.index("--resolution-level") + 1], "1")
        self.assertEqual(dp[dp.index("--cuda-device") + 1], "-1")

    def test_reglages_d_essai_sift(self):
        # SIFT : appariement exhaustif à demander (aucun vocabulaire SIFT dans l'image).
        tools = FakeTools()
        self.run_pipeline(tools, self.ns["validate_bench"]({"features": "sift", "matcher": "bruteforce",
                                                            "pairing": "exhaustive"}))
        cmds = {c[1] if c[0] == "colmap" else c[0]: c for c in tools.calls}
        em = cmds["exhaustive_matcher"]
        self.assertEqual(em[em.index("--FeatureMatching.type") + 1], "SIFT_BRUTEFORCE")

    def test_validation_bench(self):
        v = self.ns["validate_bench"]
        self.assertIsNone(v(None))
        self.assertEqual(v({}), self.ns["BENCH_DEFAULT"])
        for bad in ([], "x", {"autre": 1}, {"features": "orb"}, {"features": None},
                    {"resolution_level": 3}, {"resolution_level": True}, {"resolution_level": "1"},
                    {"resolution_level": 1.0}, {"features": "SIFT"},
                    {"number_views": 13}, {"number_views": -1}, {"densify_device": "tpu"},
                    {"mapper": "hierarchical"}, {"matcher": "loma"}, {"pairing": "sequential"},
                    {"vocab_num_images": 100}, {"vocab_num_images": 20.0},
                    {"features": "sift"}, {"features": "sift", "pairing": "vocab_tree"},
                    {"resolution_level": None}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                v(bad)

    def test_validation_bench_idempotente(self):
        # La fonction GPU revalide la forme normalisée par le serveur (None compris) : premier
        # essai réel du lot B, tout `bench` sans resolution_level/number_views échouait d'office.
        v = self.ns["validate_bench"]
        for b in ({}, {"features": "aliked", "matcher": "lightglue"}, {"resolution_level": 0},
                  {"mapper": "global", "number_views": 0}, {"features": "sift", "pairing": "exhaustive"},
                  {"vocab_num_images": 50}):
            with self.subTest(b=b):
                n = v(b)
                self.assertEqual(v(n), n)

    def test_echec_etape(self):
        res = self.run_pipeline(FakeTools(fail_at="DensifyPointCloud"))
        self.assertEqual(res["state"], "failed")
        self.assertEqual(res["step"], "DensifyPointCloud")
        err = res["error"]
        self.assertTrue(err.startswith("DensifyPointCloud a échoué\n"))
        self.assertLessEqual(len(err) - len("DensifyPointCloud a échoué\n"), 1500)
        self.assertTrue(err.endswith("FIN"))
        self.assertIsNotNone(res["finished_at"])
        self.assertFalse((self.job_dir / "outputs").exists())

    def test_aucun_modele_sfm(self):
        res = self.run_pipeline(FakeTools(models=()))
        self.assertEqual(res["state"], "failed")
        self.assertTrue(res["error"].startswith("mapper a échoué\n"))

    def test_travail_supprime_pendant_le_calcul(self):
        Gone = self.ns["Gone"]

        def update(**changes):
            if changes.get("step") == "mapper":
                raise Gone()
            return {}

        with self.assertRaises(Gone):
            self.ns["run_pipeline"]("a" * 32, 8192, self.job_dir, self.scratch, update, run=FakeTools())


# ════════════════════════════════════════════════════════════════════════════ API (I3)

try:
    import fastapi  # noqa: F401
    import httpx  # noqa: F401
    HAVE_API_DEPS = True
except ImportError:
    HAVE_API_DEPS = False


class FakeDict:
    def __init__(self):
        self.d = {}

    def get(self, k, default=None):
        return copy.deepcopy(self.d.get(k, default))

    def put(self, k, v):
        self.d[k] = copy.deepcopy(v)

    def pop(self, k):
        return self.d.pop(k)

    def items(self):
        return list(copy.deepcopy(self.d).items())


class FakeStore:
    def __init__(self):
        self.jobs = FakeDict()
        self.files = {}
        self.spawned, self.cancelled, self.warmed = [], [], 0
        self.status = {}

    def put_input(self, job_id, name, data):
        self.files[f"{job_id}/inputs/{name}"] = data

    def read_output(self, job_id, name):
        data = self.files[f"{job_id}/outputs/{name}"]
        for i in range(0, len(data), 4):
            yield data[i:i + 4]

    def remove_job_files(self, job_id):
        for k in [k for k in self.files if k.startswith(job_id + "/")]:
            del self.files[k]

    def spawn(self, job_id, mnf, bench):
        self.spawned.append((job_id, mnf, bench))
        return f"fc-{len(self.spawned)}"

    def warm(self):
        self.warmed += 1

    def cancel(self, call_id):
        self.cancelled.append(call_id)

    def call_status(self, call_id):
        return self.status.get(call_id, ("running", ""))


JPEG = b"\xff\xd8\xff\xe0" + b"j" * 100
PNG = b"\x89PNG\r\n\x1a\n" + b"p" * 100


@unittest.skipUnless(HAVE_API_DEPS, "fastapi et httpx absents (essai à jouer en conteneur)")
class ApiTests(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient

        self.rec, self.ns = load_template(lab_env())
        self.store = FakeStore()
        self.client = TestClient(self.ns["build_api"](self.store), raise_server_exceptions=False)

    def create(self, photos=3, feats=4096):
        r = self.client.post("/v1/jobs", json={"photos": photos, "max_num_features": feats})
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()["job_id"]

    def put(self, job, name, data=JPEG, ctype="image/jpeg"):
        return self.client.put(f"/v1/jobs/{job}/inputs/{name}", content=data,
                               headers={"Content-Type": ctype})

    def ready(self, n=3):
        job = self.create(photos=n)
        for i in range(n):
            self.assertEqual(self.put(job, f"p{i}.jpg").status_code, 204)
        return job

    def assert_detail(self, r, status):
        self.assertEqual(r.status_code, status, r.text)
        body = r.json()
        self.assertEqual(set(body), {"detail"})
        self.assertIsInstance(body["detail"], str)

    def test_health(self):
        r = self.client.get("/v1/health")
        self.assertEqual((r.status_code, r.json()), (200, {"ok": True}))

    def test_creation(self):
        r = self.client.post("/v1/jobs", json={"photos": 3, "max_num_features": 1024})
        self.assertEqual(r.status_code, 201)
        body = r.json()
        self.assertEqual(set(body), {"job_id", "state"})
        self.assertRegex(body["job_id"], r"^[0-9a-f]{32}$")
        self.assertEqual(body["state"], "created")

    def test_creation_refus_400(self):
        for body in ({"photos": 3}, {"max_num_features": 4096}, {"photos": 2, "max_num_features": 4096},
                     {"photos": 301, "max_num_features": 4096}, {"photos": 3, "max_num_features": 1023},
                     {"photos": 3, "max_num_features": 16385}, {"photos": True, "max_num_features": 4096},
                     {"photos": 3.0, "max_num_features": 4096}, {"photos": "3", "max_num_features": 4096},
                     {"photos": 3, "max_num_features": 4096, "autre": 1}, [], "x",
                     {"photos": 3, "max_num_features": 4096, "bench": {"features": "orb"}},
                     {"photos": 3, "max_num_features": 4096, "bench": "aliked"},
                     {"photos": 3, "max_num_features": 4096, "bench": {"x": 1}}):
            with self.subTest(body=body):
                self.assert_detail(self.client.post("/v1/jobs", json=body), 400)
        self.assert_detail(self.client.post("/v1/jobs", content=b"{pas du json",
                                            headers={"Content-Type": "application/json"}), 400)

    def test_prechauffage_a_la_creation(self):
        self.create()
        self.assertEqual(self.store.warmed, 1)
        self.create()
        self.assertEqual(self.store.warmed, 2)

        def boom():
            raise RuntimeError("pas de GPU")
        self.store.warm = boom
        self.create()                                    # le préchauffage n'est qu'une aide

    def test_bench_transmis(self):
        r = self.client.post("/v1/jobs", json={"photos": 3, "max_num_features": 4096,
                                               "bench": {"features": "aliked", "matcher": "lightglue"}})
        self.assertEqual(r.status_code, 201, r.text)
        job = r.json()["job_id"]
        expected = {**self.ns["BENCH_DEFAULT"], "features": "aliked", "matcher": "lightglue"}
        self.assertEqual(self.client.get(f"/v1/jobs/{job}").json()["bench"], expected)
        for i in range(3):
            self.put(job, f"p{i}.jpg")
        self.assertEqual(self.client.post(f"/v1/jobs/{job}/start").status_code, 202)
        self.assertEqual(self.store.spawned, [(job, 4096, expected)])

    def test_trop_de_travaux(self):
        a, b, c = self.create(), self.create(), self.create()
        self.assert_detail(self.client.post("/v1/jobs", json={"photos": 3, "max_num_features": 4096}), 409)
        self.assertEqual(self.client.delete(f"/v1/jobs/{a}").status_code, 204)
        self.create()
        # Un travail terminé ne compte plus.
        rec = self.store.jobs.get(b)
        rec["state"] = "done"
        self.store.jobs.put(b, rec)
        self.create()

    def test_menage_24h(self):
        old = self.ready()
        self.client.post(f"/v1/jobs/{old}/start")
        rec = self.store.jobs.get(old)
        rec["created_at"] = "2026-01-01T00:00:00+00:00"
        self.store.jobs.put(old, rec)
        self.assertTrue(any(k.startswith(old) for k in self.store.files))
        self.create()
        self.assertIsNone(self.store.jobs.get(old))
        self.assertIsNone(self.store.jobs.get("call/" + old))
        self.assertFalse(any(k.startswith(old) for k in self.store.files))
        self.assertEqual(self.store.cancelled, ["fc-1"])
        self.assert_detail(self.client.get(f"/v1/jobs/{old}"), 404)

    def test_depot(self):
        job = self.create()
        self.assertEqual(self.put(job, "a.jpg").status_code, 204)
        self.assertEqual(self.put(job, "b.png", PNG, "image/png").status_code, 204)
        self.assertEqual(self.put(job, "a.jpg").status_code, 204)          # remplacé, pas compté deux fois
        self.assertEqual(self.client.get(f"/v1/jobs/{job}").json()["received"], 2)
        self.assertEqual(self.store.files[f"{job}/inputs/b.png"], PNG)

    def test_depot_refus(self):
        job = self.create()
        for name in ("a.gif", "a", "a.JPG", "a b.jpg", "é.jpg", "x" * 81 + ".jpg", ".jpg"):
            with self.subTest(name=name):
                self.assert_detail(self.put(job, name), 400)
        self.assertEqual(self.client.put(f"/v1/jobs/{job}/inputs/..%2F..%2Fx.jpg", content=JPEG,
                                         headers={"Content-Type": "image/jpeg"}).status_code in (400, 404), True)
        self.assert_detail(self.put(job, "a.jpg", ctype="image/gif"), 400)
        self.assert_detail(self.put(job, "a.jpg", ctype="application/octet-stream"), 400)
        self.assert_detail(self.put(job, "a.jpg", data=PNG), 400)          # contenu ≠ type annoncé
        self.assert_detail(self.put(job, "a.jpg", data=b""), 400)
        self.assert_detail(self.put("0" * 32, "a.jpg"), 404)
        self.assert_detail(self.put("pas-un-id", "a.jpg"), 404)
        big = b"\xff\xd8\xff" + b"0" * (25 * 1024 * 1024)
        self.assert_detail(self.put(job, "gros.jpg", data=big), 413)
        self.assertEqual(self.store.files, {})

    def test_depot_au_dela_du_nombre_declare(self):
        job = self.ready(3)
        self.assert_detail(self.put(job, "p9.jpg"), 409)
        self.assertEqual(self.put(job, "p0.jpg").status_code, 204)          # remplacement permis

    def test_lancement(self):
        job = self.create()
        self.put(job, "a.jpg")
        self.assert_detail(self.client.post(f"/v1/jobs/{job}/start"), 409)   # 1 photo sur 3
        self.put(job, "b.jpg")
        self.put(job, "c.jpg")
        r = self.client.post(f"/v1/jobs/{job}/start")
        self.assertEqual((r.status_code, r.json()), (202, {"state": "queued"}))
        self.assertEqual(self.store.spawned, [(job, 4096, None)])
        self.assertIsInstance(self.store.jobs.get(job)["_queued_ts"], float)
        self.assertEqual(self.store.jobs.get("call/" + job), "fc-1")
        self.assert_detail(self.client.post(f"/v1/jobs/{job}/start"), 409)
        self.assert_detail(self.put(job, "d.jpg"), 409)
        self.assert_detail(self.client.post(f"/v1/jobs/{'0' * 32}/start"), 404)

    def test_etat_tous_les_champs(self):
        job = self.create()
        body = self.client.get(f"/v1/jobs/{job}").json()
        self.assertEqual(set(body), set(self.ns["STATE_FIELDS"]))
        self.assertEqual((body["state"], body["progress"], body["step"], body["photos"], body["received"],
                          body["timings_s"], body["registered"], body["gpu"], body["outputs"],
                          body["error"], body["finished_at"]),
                         ("created", 0, None, 3, 0, {}, None, None, [], None, None))
        self.assertEqual((body["bench"], body["startup_s"]), (None, None))
        self.assertRegex(body["created_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00$")
        self.assertFalse(any(k.startswith("_") for k in body))
        self.assert_detail(self.client.get(f"/v1/jobs/{'0' * 32}"), 404)

    def test_calcul_mort_devient_echec(self):
        job = self.ready()
        self.client.post(f"/v1/jobs/{job}/start")
        rec = self.store.jobs.get(job)
        rec.update(state="running", step="DensifyPointCloud")
        self.store.jobs.put(job, rec)
        self.assertEqual(self.client.get(f"/v1/jobs/{job}").json()["state"], "running")
        self.store.status["fc-1"] = ("failed", "délai de calcul dépassé (2 h)")
        body = self.client.get(f"/v1/jobs/{job}").json()
        self.assertEqual(body["state"], "failed")
        self.assertEqual(body["error"], "DensifyPointCloud a échoué\ndélai de calcul dépassé (2 h)")

    def test_sorties(self):
        job = self.ready()
        self.assert_detail(self.client.get(f"/v1/jobs/{job}/outputs/scene_dense_texture.ply"), 409)
        data = bytes(range(256)) * 3
        self.store.files[f"{job}/outputs/scene_dense_texture.ply"] = data
        rec = self.store.jobs.get(job)
        rec.update(state="done", outputs=[{"name": "scene_dense_texture.ply", "size": len(data)}])
        self.store.jobs.put(job, rec)
        r = self.client.get(f"/v1/jobs/{job}/outputs/scene_dense_texture.ply")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["content-type"], "application/octet-stream")
        self.assertEqual(r.content, data)
        self.assertEqual(self.client.get(f"/v1/jobs/{job}").json()["outputs"],
                         [{"name": "scene_dense_texture.ply", "size": len(data)}])
        for name in ("cameras.txt", "points3D.txt", "evil.sh", "scene_dense_texture.ply.bak"):
            with self.subTest(name=name):
                self.assert_detail(self.client.get(f"/v1/jobs/{job}/outputs/{name}"), 404)
        self.assert_detail(self.client.get(f"/v1/jobs/{'0' * 32}/outputs/cameras.txt"), 404)

    def test_suppression(self):
        job = self.ready()
        self.client.post(f"/v1/jobs/{job}/start")
        r = self.client.delete(f"/v1/jobs/{job}")
        self.assertEqual((r.status_code, r.content), (204, b""))
        self.assertEqual(self.store.cancelled, ["fc-1"])
        self.assertEqual(self.store.files, {})
        self.assertEqual(self.store.jobs.d, {})
        self.assert_detail(self.client.delete(f"/v1/jobs/{job}"), 404)

    def test_route_inconnue_corps_detail(self):
        self.assert_detail(self.client.get("/v1/autre"), 404)
        self.assert_detail(self.client.get("/v1/jobs"), 405)

    def test_erreur_interne_corps_detail(self):
        def boom(*a):
            raise RuntimeError("secret interne")
        self.store.spawn = boom
        job = self.ready()
        r = self.client.post(f"/v1/jobs/{job}/start")
        self.assert_detail(r, 500)
        self.assertNotIn("secret", r.text)
        self.assertEqual(self.client.get(f"/v1/jobs/{job}").json()["state"], "created")
