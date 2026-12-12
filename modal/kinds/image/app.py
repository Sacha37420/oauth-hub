"""Gabarit Modal « image » : diffusers + SDXL Turbo (4 étapes, guidance 0).

Sert exactement (contrat I3) :
    POST /v1/images/generations
         {"prompt": str, "size": "256x256"|"512x512"|"1024x1024", "response_format": "b64_json", "n": 1}
      → 200 {"data": [{"b64_json": str}]}   (PNG en base64)
    400 si un champ est hors de ces valeurs (seul n=1 et response_format="b64_json" sont servis).

Paramétré **uniquement** par les variables LAB_* que l'exécuteur calcule depuis `catalogue.json`,
recopiées dans l'image (`Image.env`) parce que ce fichier est réimporté dans le conteneur distant.
Aucun `import torch`/`diffusers`/`fastapi` au niveau du module : localement seul `modal` est installé.
Réglages fixes : 0 conteneur au repos, 1 au plus, arrêt après 120 s, jamais `unauthenticated=True`.
"""
import os
import re

import modal

_LAB_KEYS = ("LAB_SERVICE", "LAB_MODEL_ID", "LAB_HF_REPO", "LAB_HF_REVISION", "LAB_GPU",
             "LAB_TOOL_CALL_PARSER", "LAB_MAX_MODEL_LEN")
LAB = {k: os.environ[k] for k in _LAB_KEYS}


def _need(ok):
    if not ok:
        raise ValueError("paramètre LAB_* hors forme")


_need(re.fullmatch(r"[a-z][a-z0-9-]{0,30}", LAB["LAB_SERVICE"]))
_need(re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,62}", LAB["LAB_MODEL_ID"]))
_need(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*", LAB["LAB_HF_REPO"]))
_need(re.fullmatch(r"[0-9a-f]{40}", LAB["LAB_HF_REVISION"]))
_need(LAB["LAB_GPU"] in ("L4", "cpu"))

HF_CACHE = "/root/.cache/huggingface"
SIZES = {"256x256": 256, "512x512": 512, "1024x1024": 1024}
MAX_PROMPT = 2000
STEPS = 4
GUIDANCE = 0.0

image = (
    modal.Image.debian_slim(python_version="3.12")
    .uv_pip_install(
        "torch==2.7.1",
        "diffusers==0.34.0",
        "transformers==4.53.2",
        "accelerate==1.9.0",
        "safetensors==0.5.3",
        "pillow==11.3.0",
        "fastapi==0.116.1",
        "uvicorn==0.35.0",
    )
    .env({**LAB, "HF_XET_HIGH_PERFORMANCE": "1", "HF_HUB_DISABLE_TELEMETRY": "1",
          "DO_NOT_TRACK": "1"})
)

hf_cache = modal.Volume.from_name("lab-hf-cache", create_if_missing=True)

app = modal.App(os.environ["LAB_SERVICE"])


def _build_api(pipe, device):
    """Construit l'app FastAPI. N'est appelé que dans le conteneur (imports lourds ici)."""
    import base64
    import io
    import threading

    import torch
    from fastapi import FastAPI, Request
    from fastapi.responses import JSONResponse
    from starlette.concurrency import run_in_threadpool

    lock = threading.Lock()
    api = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    def error(status, detail):
        return JSONResponse(status_code=status, content={"detail": detail})

    @api.post("/v1/images/generations")
    async def generate(request: Request):
        raw = await request.body()
        if len(raw) > 64 * 1024:
            return error(413, "requête trop volumineuse")
        try:
            body = await request.json()
        except ValueError:
            return error(400, "corps JSON illisible")
        if not isinstance(body, dict):
            return error(400, "corps JSON illisible")
        prompt = body.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > MAX_PROMPT:
            return error(400, "prompt invalide")
        size = body.get("size", "512x512")
        if not isinstance(size, str) or size not in SIZES:
            return error(400, "size invalide")
        if body.get("response_format", "b64_json") != "b64_json":
            return error(400, "response_format invalide")
        n = body.get("n", 1)
        if n != 1 or isinstance(n, bool):
            return error(400, "n invalide (1 seulement)")
        px = SIZES[size]

        def run():
            with lock, torch.inference_mode():
                return pipe(prompt=prompt, num_inference_steps=STEPS, guidance_scale=GUIDANCE,
                            width=px, height=px).images[0]

        img = await run_in_threadpool(run)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return {"data": [{"b64_json": base64.b64encode(buf.getvalue()).decode("ascii")}]}

    return api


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
        import threading

        import torch
        import uvicorn
        from diffusers import AutoPipelineForText2Image

        device = "cuda" if torch.cuda.is_available() else "cpu"
        dtype = torch.float16 if device == "cuda" else torch.float32
        pipe = AutoPipelineForText2Image.from_pretrained(
            LAB["LAB_HF_REPO"], revision=LAB["LAB_HF_REVISION"], torch_dtype=dtype,
            variant="fp16" if device == "cuda" else None, use_safetensors=True,
        ).to(device)
        pipe.set_progress_bar_config(disable=True)
        config = uvicorn.Config(_build_api(pipe, device), host="0.0.0.0", port=8000,
                                log_level="warning", access_log=False)
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()

    @modal.exit()
    def stop(self):
        self.server.should_exit = True
