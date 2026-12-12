"""Gabarit Modal « chat » : vLLM, API OpenAI (`POST /v1/chat/completions`, outils compris).

Seul code du lab déployé chez Modal. Paramétré **uniquement** par les variables LAB_* que
l'exécuteur d'oauth-hub calcule depuis `catalogue.json`. Ce fichier est importé deux fois :
- sur l'exécuteur, par `modal deploy` : les LAB_* viennent de l'environnement du sous-processus ;
- dans le conteneur distant : elles n'y existent que parce qu'elles sont recopiées dans l'image
  (`Image.env`) ci-dessous.
Aucun `import vllm` ici : vLLM n'existe que dans l'image, il est lancé en sous-processus.
Réglages fixes (non paramétrables) : 0 conteneur au repos, 1 au plus, arrêt après 120 s sans
requête, point d'accès protégé par jeton de proxy (jamais `unauthenticated=True`).
"""
import os
import re
import subprocess

import modal

_LAB_KEYS = ("LAB_SERVICE", "LAB_MODEL_ID", "LAB_HF_REPO", "LAB_HF_REVISION", "LAB_GPU",
             "LAB_TOOL_CALL_PARSER", "LAB_MAX_MODEL_LEN")
LAB = {k: os.environ[k] for k in _LAB_KEYS}


def _need(ok):
    if not ok:
        raise ValueError("paramètre LAB_* hors forme")


# Défense en profondeur : mêmes formes que la validation du catalogue.
_need(re.fullmatch(r"[a-z][a-z0-9-]{0,30}", LAB["LAB_SERVICE"]))
_need(re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,62}", LAB["LAB_MODEL_ID"]))
_need(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*", LAB["LAB_HF_REPO"]))
_need(re.fullmatch(r"[0-9a-f]{40}", LAB["LAB_HF_REVISION"]))
_need(LAB["LAB_GPU"] in ("L4", "cpu"))
_need(re.fullmatch(r"[a-z0-9_]{1,40}", LAB["LAB_TOOL_CALL_PARSER"]))
_need(re.fullmatch(r"[0-9]{3,6}", LAB["LAB_MAX_MODEL_LEN"]))

HF_CACHE = "/root/.cache/huggingface"

image = (
    modal.Image.from_registry("nvidia/cuda:12.9.0-devel-ubuntu22.04", add_python="3.12")
    .entrypoint([])
    .uv_pip_install("vllm==0.21.0", "transformers==5.8.1")
    .env({**LAB, "HF_XET_HIGH_PERFORMANCE": "1", "HF_HUB_DISABLE_TELEMETRY": "1",
          "VLLM_NO_USAGE_STATS": "1", "DO_NOT_TRACK": "1",
          # Contrat v4 (I3) : le client n'envoie pas `model` et l'endpoint ignore une valeur
          # présente. vLLM 0.21.0 accepte déjà un `model` absent
          # (`OpenAIServing._is_model_supported` : `if not model_name: return True`) ; cette
          # variable lui fait accepter aussi toute valeur (`VLLM_SKIP_MODEL_NAME_VALIDATION`,
          # vllm/envs.py). L'espace de travail (I6) envoie l'identifiant du catalogue, qui est
          # aussi exactement le `--served-model-name`.
          "VLLM_SKIP_MODEL_NAME_VALIDATION": "1"})
)

hf_cache = modal.Volume.from_name("lab-hf-cache", create_if_missing=True)

app = modal.App(os.environ["LAB_SERVICE"])


@app.server(
    image=image,
    gpu=None if LAB["LAB_GPU"] == "cpu" else LAB["LAB_GPU"],
    volumes={HF_CACHE: hf_cache},
    min_containers=0,
    max_containers=1,
    scaledown_window=120,
    startup_timeout=600,
    port=8000,
)
class Server:
    @modal.enter()
    def start(self):
        cmd = [
            "vllm", "serve", LAB["LAB_HF_REPO"],
            "--revision", LAB["LAB_HF_REVISION"],
            "--served-model-name", LAB["LAB_MODEL_ID"],
            "--enable-auto-tool-choice",
            "--tool-call-parser", LAB["LAB_TOOL_CALL_PARSER"],
            "--max-model-len", LAB["LAB_MAX_MODEL_LEN"],
            "--enforce-eager",
            "--host", "0.0.0.0", "--port", "8000",
        ]
        self.process = subprocess.Popen(cmd)

    @modal.exit()
    def stop(self):
        self.process.terminate()
