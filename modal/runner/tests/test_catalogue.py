"""Validation du vrai catalogue.json et refus des formes interdites."""
import copy
import json
import os
import unittest

from runner.catalogue import (CatalogueError, load_catalogue, service_env, validate_catalogue)

from .helpers import MODAL_ROOT

PATH = os.path.join(MODAL_ROOT, "catalogue.json")


class CatalogueTests(unittest.TestCase):
    def setUp(self):
        with open(PATH, encoding="utf-8") as f:
            self.raw = json.load(f)

    def test_vrai_catalogue_valide(self):
        cat = load_catalogue(PATH)
        kinds = {m["kind"] for m in cat["models"].values()}
        self.assertEqual(kinds, {"chat", "ocr", "image"})
        for m in cat["models"].values():
            self.assertLessEqual(m["size_b"], 8)

    def _bad(self, mutate):
        data = copy.deepcopy(self.raw)
        mutate(data)
        with self.assertRaises(CatalogueError):
            validate_catalogue(data)

    def test_refus(self):
        q = "qwen3-4b-instruct"
        self._bad(lambda d: d["models"][q].update(extra=1))
        self._bad(lambda d: d["models"][q].update(size_b=9))
        self._bad(lambda d: d["models"][q].update(size_b=True))
        self._bad(lambda d: d["models"][q].update(revision="main"))
        self._bad(lambda d: d["models"][q].update(gpu="H100"))
        self._bad(lambda d: d["models"][q].update(hf_repo="../x"))
        self._bad(lambda d: d["models"][q].pop("tool_call_parser"))
        self._bad(lambda d: d["models"][q].pop("max_model_len"))
        self._bad(lambda d: d["models"]["sdxl-turbo"].update(tool_call_parser="hermes"))
        self._bad(lambda d: d["models"]["sdxl-turbo"].update(max_model_len=1024))
        self._bad(lambda d: d["models"]["deepseek-ocr"].update(tool_call_parser="hermes"))
        self._bad(lambda d: d["models"].update({"Majuscule": d["models"][q]}))
        self._bad(lambda d: d.update(version=2))
        self._bad(lambda d: d.update(autre=1))

    def test_service_env(self):
        cat = load_catalogue(PATH)
        env = service_env({"name": "lecture", "kind": "ocr", "model": "deepseek-ocr"}, cat)
        self.assertEqual(env, {
            "LAB_SERVICE": "lecture", "LAB_MODEL_ID": "deepseek-ocr",
            "LAB_HF_REPO": "deepseek-ai/DeepSeek-OCR",
            "LAB_HF_REVISION": cat["models"]["deepseek-ocr"]["revision"],
            "LAB_GPU": "L4", "LAB_TOOL_CALL_PARSER": "", "LAB_MAX_MODEL_LEN": "8192"})
