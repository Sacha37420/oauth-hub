"""Gabarit Modal « ocr » : DeepSeek-OCR, document (PDF, PNG, JPEG) vers Markdown.

Sert exactement (contrat I3) :
    POST /v1/ocr  {"document": "<base64>", "mime": "application/pdf"|"image/png"|"image/jpeg"}
               → 200 {"markdown": str, "pages": int}
    400 corps illisible, base64 invalide ou mime inconnu ; 413 au-delà de 20 Mo décodés.

Choix documenté : moteur vLLM **hors ligne** (`vllm.LLM`) chargé dans le même processus que le petit
serveur FastAPI/uvicorn (port 8000), pas de second serveur interne sur 8001 — un seul processus à
surveiller, et les pages d'un PDF partent en un seul lot. Les appels au moteur sont sérialisés
(verrou) : un conteneur, une requête de génération à la fois. Un PDF est rendu page par page
(pypdfium2, 144 dpi) ; chaque page est une entrée du lot ; les Markdown sont joints par un saut de
page `\\n\\n---\\n\\n`.

Paramétré **uniquement** par les variables LAB_* que l'exécuteur calcule depuis `catalogue.json`,
recopiées dans l'image (`Image.env`) parce que ce fichier est réimporté dans le conteneur distant.
Aucun `import vllm`/`torch`/`fastapi` au niveau du module : localement seul `modal` est installé.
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
_need(re.fullmatch(r"[0-9]{3,6}", LAB["LAB_MAX_MODEL_LEN"]))

HF_CACHE = "/root/.cache/huggingface"
MAX_DOCUMENT_BYTES = 20 * 1024 * 1024
MAX_BODY_BYTES = MAX_DOCUMENT_BYTES * 4 // 3 + 64 * 1024   # base64 + enveloppe JSON
MIMES = ("application/pdf", "image/png", "image/jpeg")
PROMPT = "<image>\n<|grounding|>Convert the document to markdown. "
PAGE_BREAK = "\n\n---\n\n"
RENDER_SCALE = 2.0   # 72 dpi × 2

image = (
    modal.Image.from_registry("nvidia/cuda:12.9.0-devel-ubuntu22.04", add_python="3.12")
    .entrypoint([])
    # fastapi, uvicorn et pillow viennent des dépendances épinglées par vllm==0.21.0.
    .uv_pip_install("vllm==0.21.0", "transformers==5.8.1", "pypdfium2==4.30.0")
    .env({**LAB, "HF_XET_HIGH_PERFORMANCE": "1", "HF_HUB_DISABLE_TELEMETRY": "1",
          "VLLM_NO_USAGE_STATS": "1", "DO_NOT_TRACK": "1"})
)

hf_cache = modal.Volume.from_name("lab-hf-cache", create_if_missing=True)

app = modal.App(os.environ["LAB_SERVICE"])


def _strip_grounding(text):
    """Retire les balises de mise en page de DeepSeek-OCR (<|ref|>…<|/ref|><|det|>…<|/det|>)."""
    text = re.sub(r"<\|det\|>.*?<\|/det\|>", "", text, flags=re.S)
    text = re.sub(r"<\|/?ref\|>", "", text)
    text = re.sub(r"<\|[a-z_▁]+\|>", "", text)
    return text.strip()


def _build_api(engine):
    """Construit l'app FastAPI. N'est appelé que dans le conteneur (imports lourds ici)."""
    import base64
    import binascii
    import io
    import json
    import threading

    from fastapi import FastAPI, Request
    from fastapi.responses import JSONResponse
    from PIL import Image
    from starlette.concurrency import run_in_threadpool

    lock = threading.Lock()
    api = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    def error(status, detail):
        return JSONResponse(status_code=status, content={"detail": detail})

    def pages_of(data, mime):
        if mime == "application/pdf":
            import pypdfium2 as pdfium

            pdf = pdfium.PdfDocument(data)
            try:
                for i in range(len(pdf)):
                    page = pdf[i]
                    try:
                        yield page.render(scale=RENDER_SCALE).to_pil().convert("RGB")
                    finally:
                        page.close()
            finally:
                pdf.close()
        else:
            yield Image.open(io.BytesIO(data)).convert("RGB")

    @api.post("/v1/ocr")
    async def ocr(request: Request):
        length = request.headers.get("content-length")
        if length and length.isdigit() and int(length) > MAX_BODY_BYTES:
            return error(413, "document trop volumineux (20 Mo au plus)")
        raw = await request.body()
        if len(raw) > MAX_BODY_BYTES:
            return error(413, "document trop volumineux (20 Mo au plus)")
        try:
            body = json.loads(raw)
        except ValueError:
            return error(400, "corps JSON illisible")
        if not isinstance(body, dict) or not isinstance(body.get("document"), str):
            return error(400, "champ document manquant")
        mime = body.get("mime")
        if mime not in MIMES:
            return error(400, "mime non pris en charge")
        try:
            data = base64.b64decode(body["document"], validate=True)
        except (binascii.Error, ValueError):
            return error(400, "base64 invalide")
        if len(data) > MAX_DOCUMENT_BYTES:
            return error(413, "document trop volumineux (20 Mo au plus)")
        try:
            images = await run_in_threadpool(lambda: list(pages_of(data, mime)))
        except Exception:
            return error(400, "document illisible")
        if not images:
            return error(400, "document sans page")
        inputs = [{"prompt": PROMPT, "multi_modal_data": {"image": im}} for im in images]

        def generate():
            with lock:   # un lot à la fois sur le moteur
                return engine.generate(inputs)

        outputs = await run_in_threadpool(generate)
        markdown = PAGE_BREAK.join(_strip_grounding(o.outputs[0].text) for o in outputs)
        return {"markdown": markdown, "pages": len(images)}

    return api


class _Engine:
    """Moteur vLLM hors ligne + paramètres d'échantillonnage recommandés pour DeepSeek-OCR."""

    def __init__(self):
        from vllm import LLM, SamplingParams

        max_len = int(LAB["LAB_MAX_MODEL_LEN"])
        kwargs = dict(
            model=LAB["LAB_HF_REPO"], revision=LAB["LAB_HF_REVISION"],
            max_model_len=max_len, enable_prefix_caching=False, mm_processor_cache_gb=0,
            enforce_eager=True,
        )
        extra = {}
        try:   # processeur anti-répétition fourni par vLLM pour ce modèle (recette vLLM)
            from vllm.model_executor.models.deepseek_ocr import NGramPerReqLogitsProcessor
            kwargs["logits_processors"] = [NGramPerReqLogitsProcessor]
            extra = {"ngram_size": 30, "window_size": 90, "whitelist_token_ids": {128821, 128822}}
        except ImportError:
            pass
        self.llm = LLM(**kwargs)
        self.params = SamplingParams(temperature=0.0, max_tokens=max_len // 2,
                                     skip_special_tokens=False, extra_args=extra or None)

    def generate(self, inputs):
        return self.llm.generate(inputs, self.params, use_tqdm=False)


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

        import uvicorn

        engine = _Engine()   # charge le modèle avant d'ouvrir le port
        config = uvicorn.Config(_build_api(engine), host="0.0.0.0", port=8000, log_level="warning",
                                access_log=False)
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()

    @modal.exit()
    def stop(self):
        self.server.should_exit = True
