"""Gabarit Modal « recon3d » : reconstruction photo → maillage texturé (COLMAP + OpenMVS sur GPU L4).

Contrat atelier-3d-modal v1, interfaces I2 (paramètres) et I3 (API). Travail **asynchrone** :
    GET    /v1/health                          → 200 {"ok": true}
    POST   /v1/jobs                            {"photos": 3..300, "max_num_features": 1024..16384}
                                               → 201 {"job_id", "state": "created"}
    PUT    /v1/jobs/<id>/inputs/<nom>          octets bruts image/jpeg|image/png, ≤ 25 Mio → 204
    POST   /v1/jobs/<id>/start                 → 202 {"state": "queued"}
    GET    /v1/jobs/<id>                       → 200 objet État (toujours tous les champs)
    GET    /v1/jobs/<id>/outputs/<nom>         → 200 octets, envoyés par morceaux
    DELETE /v1/jobs/<id>                       → 204 (annule le calcul, supprime les fichiers)
Toute erreur : {"detail": "<message fixe en français>"}.

Pièces : le serveur (classe `Server`, `@app.server`, CPU, lu par `runner/geturl.py`) ne calcule
rien ; il range les photos dans le volume `lab-recon3d-work` (API distante du volume : pas de
montage, donc jamais de `reload()` concurrent d'une lecture), tient l'état dans le dictionnaire
`lab-recon3d-jobs` et lance la fonction `reconstruct` (GPU L4) par `spawn()`.

Dictionnaire : clé `<job_id>` = l'état (champs publics + `_inputs`, `_max_num_features`) ; clé
`call/<job_id>` = identifiant du `FunctionCall`, écrit par le serveur seul. Après le lancement, seul
`reconstruct` écrit l'état (le serveur n'y touche plus que pour constater un calcul mort ou pour
supprimer) : aucune écriture concurrente du même enregistrement.

Annulation (`DELETE`, ménage) : `FunctionCall.cancel(terminate_containers=True)`, puis attente
bornée (60 s, sondage `get(timeout=0)` toutes les secondes) que l'appel ne soit plus en cours, puis
suppression des fichiers et de l'état. `reconstruct` relit l'état avant chaque écriture et s'arrête
s'il a disparu.

Paramétré **uniquement** par les variables LAB_* d'I2, revalidées ici, recopiées dans les images
(`Image.env`) parce que ce fichier est réimporté dans chaque conteneur distant. Aucun import lourd
au niveau du module : localement seul `modal` est installé. Réglages fixes du serveur : 0 conteneur
au repos, 1 au plus, arrêt après 120 s, jamais `unauthenticated=True`.
"""
import os
import re

import modal

_LAB_KEYS = ("LAB_SERVICE", "LAB_MODEL_ID", "LAB_GPU", "LAB_CUDA_BASE", "LAB_COLMAP", "LAB_OPENMVS")
LAB = {k: os.environ[k] for k in _LAB_KEYS}


def _need(ok):
    if not ok:
        raise ValueError("paramètre LAB_* hors forme")


# Défense en profondeur : mêmes formes que la validation du catalogue (I1).
_need(re.fullmatch(r"[a-z][a-z0-9-]{0,30}", LAB["LAB_SERVICE"]))
_need(re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,62}", LAB["LAB_MODEL_ID"]))
_need(LAB["LAB_GPU"] == "L4")
_need(re.fullmatch(r"nvidia/cuda:[0-9][0-9a-z.-]*@sha256:[0-9a-f]{64}", LAB["LAB_CUDA_BASE"]))
_need(re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", LAB["LAB_COLMAP"]))
_need(re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", LAB["LAB_OPENMVS"]))

WORK_VOLUME = "lab-recon3d-work"
JOBS_DICT = "lab-recon3d-jobs"
WORK_MOUNT = "/work"

PHOTOS_MIN, PHOTOS_MAX = 3, 300
FEATURES_MIN, FEATURES_MAX = 1024, 16384
MAX_ACTIVE_JOBS = 3
MAX_INPUT_BYTES = 25 * 1024 * 1024
MAX_JSON_BYTES = 4096
PURGE_AFTER_S = 24 * 3600
ERROR_TAIL_CHARS = 1500
CANCEL_WAIT_S = 60
RECONSTRUCT_TIMEOUT_S = 7200

JOB_ID_RE = re.compile(r"[0-9a-f]{32}")
INPUT_NAME_RE = re.compile(r"[A-Za-z0-9_.-]{1,80}\.(jpg|jpeg|png)")
OUTPUT_NAME_RE = re.compile(r"scene_dense_texture\.ply|scene_dense_texture[0-9]+\.(png|jpg)"
                            r"|cameras\.txt|images\.txt")
INPUT_TYPES = {"image/jpeg": (b"\xff\xd8\xff",), "image/png": (b"\x89PNG\r\n\x1a\n",)}

ACTIVE_STATES = ("created", "queued", "running")
STATE_FIELDS = ("job_id", "state", "progress", "step", "message", "photos", "received",
                "timings_s", "registered", "gpu", "outputs", "error", "created_at", "finished_at")
CALL_PREFIX = "call/"

# Étapes, progression et messages : ceux de `run_reconstruction` d'atelier-3d.
STEPS = {
    "feature_extractor": (5, "Extraction des points d'intérêt (SIFT)…"),
    "exhaustive_matcher": (20, "Mise en correspondance des photos…"),
    "mapper": (40, "Reconstruction des poses caméra (SfM)…"),
    "image_undistorter": (50, "Undistortion des images…"),
    "InterfaceCOLMAP": (55, "Conversion vers OpenMVS…"),
    "DensifyPointCloud": (60, "Densification du nuage de points…"),
    "ReconstructMesh": (85, "Reconstruction du maillage…"),
    "TextureMesh": (92, "Texturage du maillage…"),
}

# Recette de chantiers/atelier-3d-modal/lot0/Dockerfile.cuda (elle-même celle du Dockerfile
# d'atelier-3d, CUDA activé pour l'architecture 8.9 = L4). Versions issues du catalogue, validées
# ci-dessus (aucun caractère de shell possible).
_APT_COLMAP = (
    "apt-get update && apt-get install -y --no-install-recommends "
    "git cmake ninja-build build-essential ca-certificates "
    "libboost-program-options-dev libboost-graph-dev libboost-system-dev "
    "libeigen3-dev libflann-dev libfreeimage-dev libmetis-dev "
    "libgoogle-glog-dev libgtest-dev libsqlite3-dev libglew-dev "
    "libcgal-dev libceres-dev && rm -rf /var/lib/apt/lists/*"
)
_BUILD_COLMAP = (
    f"git clone --branch {LAB['LAB_COLMAP']} --depth 1 https://github.com/colmap/colmap.git /opt/colmap"
    " && cmake -S /opt/colmap -B /opt/colmap/build -GNinja -DCUDA_ENABLED=ON"
    " -DCMAKE_CUDA_ARCHITECTURES=89 -DGUI_ENABLED=OFF -DCMAKE_BUILD_TYPE=Release"
    " -DCMAKE_INSTALL_PREFIX=/usr/local"
    " && cmake --build /opt/colmap/build -j\"$(nproc)\""
    " && cmake --install /opt/colmap/build && rm -rf /opt/colmap"
)
_APT_OPENMVS = (
    "apt-get update && apt-get install -y --no-install-recommends "
    "libpng-dev libjpeg-dev libtiff-dev libglu1-mesa-dev libglew-dev libglfw3-dev "
    "libboost-iostreams-dev libboost-serialization-dev libboost-thread-dev "
    "libopencv-dev libgmp-dev libmpfr-dev zlib1g-dev python3-dev libnanoflann-dev "
    "&& rm -rf /var/lib/apt/lists/*"
)
_BUILD_EIGEN = (
    "git clone --depth 1 https://gitlab.com/libeigen/eigen --branch 3.4 /opt/eigen"
    " && cmake -S /opt/eigen -B /opt/eigen/build"
    " && cmake --build /opt/eigen/build -j\"$(nproc)\" --target install && rm -rf /opt/eigen"
)
_BUILD_CGAL = (
    "git clone --depth 1 https://github.com/cgal/cgal --branch v6.0.1 /opt/cgal"
    " && cmake -S /opt/cgal -B /opt/cgal/build"
    " && cmake --build /opt/cgal/build -j\"$(nproc)\" --target install && rm -rf /opt/cgal"
)
_CLONE_VCG = "git clone --depth 1 https://github.com/cdcseacave/VCG.git /opt/vcglib"
# Correctif formatTime (abort sous _FORTIFY_SOURCE=2), cf. Dockerfile d'atelier-3d.
# Pilote CUDA : le build Modal n'a pas de GPU, donc pas de libcuda.so ; FindCUDA laisse
# CUDA_CUDA_LIBRARY à NOTFOUND et la génération échoue (libs/MVS le lie). On désigne le stub de
# l'image devel (SONAME libcuda.so.1, résolu au run par le pilote de Modal). Lien par chemin complet :
# aucun LIBRARY_PATH nécessaire. `cmake --install` remplace le RPATH de l'arbre de build par
# CMAKE_INSTALL_RPATH (vide ; OpenMVS v2.3.0 n'en pose aucun) : les binaires installés ne pointent pas
# vers stubs/ — vérifié ci-dessous, la construction échoue sinon.
_BUILD_OPENMVS = (
    f"git clone --branch {LAB['LAB_OPENMVS']} --depth 1 https://github.com/cdcseacave/openMVS.git /opt/openMVS"
    " && sed -i 's/_sntprintf(buf+len, 128,/_sntprintf(buf+len, 128-len,/g' /opt/openMVS/libs/Common/Util.h"
    " && cmake -S /opt/openMVS -B /opt/openMVS/build -DCMAKE_BUILD_TYPE=Release -DVCG_ROOT=/opt/vcglib"
    " -DOpenMVS_USE_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=89 -DOpenMVS_BUILD_VIEWER=OFF"
    " -DCUDA_CUDA_LIBRARY=/usr/local/cuda/lib64/stubs/libcuda.so"
    " -DOpenMVS_USE_BREAKPAD=OFF -DOpenMVS_USE_PYTHON=OFF -DOpenMVS_ENABLE_TESTS=OFF"
    " -DCMAKE_INSTALL_PREFIX=/usr/local"
    " && cmake --build /opt/openMVS/build -j\"$(nproc)\""
    " && cmake --install /opt/openMVS/build"
    " && for f in /usr/local/bin/OpenMVS/*; do if readelf -d \"$f\" 2>/dev/null | grep -q stubs;"
    " then echo \"RPATH vers stubs/ dans $f\" >&2; exit 1; fi; done"
    " && rm -rf /opt/openMVS /opt/vcglib"
)
BUILD_COMMANDS = (_APT_COLMAP, _BUILD_COLMAP, _APT_OPENMVS, _BUILD_EIGEN, _BUILD_CGAL, _CLONE_VCG,
                  _BUILD_OPENMVS)
OPENMVS_BIN = "/usr/local/bin/OpenMVS"

recon_image = (
    modal.Image.from_registry(LAB["LAB_CUDA_BASE"], add_python="3.12")
    .entrypoint([])
    .env({"DEBIAN_FRONTEND": "noninteractive"})
    .run_commands(*BUILD_COMMANDS)
    .env(LAB)
)

server_image = (
    modal.Image.debian_slim(python_version="3.12")
    .uv_pip_install("fastapi==0.115.6", "uvicorn==0.34.0")
    .env(LAB)
)

work = modal.Volume.from_name(WORK_VOLUME, create_if_missing=True)
jobs = modal.Dict.from_name(JOBS_DICT, create_if_missing=True)

app = modal.App(os.environ["LAB_SERVICE"])


# ════════════════════════════════════════════════════════════════════════════ état d'un travail

def _now():
    from datetime import datetime, timezone

    return datetime.now(timezone.utc)


def _iso(dt):
    return dt.isoformat(timespec="seconds")


def _age_s(iso, now):
    from datetime import datetime

    try:
        return (now - datetime.fromisoformat(iso)).total_seconds()
    except (TypeError, ValueError):
        return PURGE_AFTER_S + 1   # date illisible : traité comme périmé


def new_record(job_id, photos, max_num_features, now):
    return {
        "job_id": job_id, "state": "created", "progress": 0, "step": None,
        "message": "En attente des photos.", "photos": photos, "received": 0, "timings_s": {},
        "registered": None, "gpu": None, "outputs": [], "error": None,
        "created_at": _iso(now), "finished_at": None,
        "_inputs": [], "_max_num_features": max_num_features,
    }


def public(record):
    out = {k: record.get(k) for k in STATE_FIELDS}
    if out["state"] != "done":
        out["outputs"] = []
    return out


def failure_text(step, tail=""):
    text = f"{step} a échoué"
    tail = (tail or "").strip()[-ERROR_TAIL_CHARS:]
    return f"{text}\n{tail}" if tail else text


# ════════════════════════════════════════════════════════════════════════════ API (serveur)

class Gone(Exception):
    """Le travail a été supprimé pendant le calcul."""


def build_api(store):
    """Construit l'app FastAPI. N'est appelé que dans le conteneur (ou par les essais).

    `store` porte les accès distants : `jobs` (dictionnaire : get, put, pop, items),
    `put_input(job_id, nom, octets)`, `read_output(job_id, nom)` (itérateur d'octets),
    `remove_job_files(job_id)`, `spawn(job_id, max_num_features)` → id d'appel,
    `cancel(call_id)` (annule et attend), `call_status(call_id)` → ("running"|"finished"|"failed", raison).
    """
    import json
    import secrets
    import threading

    from fastapi import FastAPI, Request
    from fastapi.responses import JSONResponse, Response, StreamingResponse
    from starlette.concurrency import run_in_threadpool
    from starlette.exceptions import HTTPException as StarletteHTTPException

    mutex = threading.Lock()   # un conteneur au plus : verrou suffisant pour les écritures du serveur
    api = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    jobs_ = store.jobs

    def error(status, detail):
        return JSONResponse(status_code=status, content={"detail": detail})

    @api.exception_handler(StarletteHTTPException)
    async def http_error(request, exc):
        return error(exc.status_code, "route inconnue" if exc.status_code == 404 else "requête refusée")

    @api.exception_handler(Exception)
    async def internal_error(request, exc):
        return error(500, "erreur interne")

    def get_record(job_id):
        if not isinstance(job_id, str) or not JOB_ID_RE.fullmatch(job_id):
            return None
        rec = jobs_.get(job_id)
        return rec if isinstance(rec, dict) else None

    def pop(key):
        try:
            jobs_.pop(key)
        except KeyError:
            pass

    def delete_job(job_id, rec):
        call_id = jobs_.get(CALL_PREFIX + job_id)
        if call_id and rec.get("state") in ("queued", "running"):
            store.cancel(call_id)
        store.remove_job_files(job_id)
        pop(job_id)
        pop(CALL_PREFIX + job_id)

    def purge_and_count(now):
        active = 0
        entries = list(jobs_.items())
        job_ids = {k for k, _ in entries if isinstance(k, str) and JOB_ID_RE.fullmatch(k)}
        for key, rec in entries:
            if not isinstance(key, str):
                continue
            if key.startswith(CALL_PREFIX):
                if key[len(CALL_PREFIX):] not in job_ids:
                    pop(key)   # appel orphelin
                continue
            if key not in job_ids or not isinstance(rec, dict):
                pop(key)
                continue
            if _age_s(rec.get("created_at"), now) > PURGE_AFTER_S:
                delete_job(key, rec)
            elif rec.get("state") in ACTIVE_STATES:
                active += 1
        return active

    def reconcile(job_id, rec):
        """Calcul mort sans avoir écrit son état final (délai de 2 h, conteneur perdu…) ⇒ échec."""
        if rec.get("state") not in ("queued", "running"):
            return rec
        call_id = jobs_.get(CALL_PREFIX + job_id)
        if not call_id:
            return rec
        status, reason = store.call_status(call_id)
        if status == "running":
            return rec
        with mutex:
            cur = jobs_.get(job_id)
            if not isinstance(cur, dict) or cur.get("state") not in ("queued", "running"):
                return cur if isinstance(cur, dict) else rec
            cur.update(state="failed", message="La reconstruction a échoué.",
                       error=failure_text(cur.get("step") or "reconstruct", reason),
                       finished_at=_iso(_now()))
            jobs_.put(job_id, cur)
            return cur

    # ── routes ────────────────────────────────────────────────────────────────────────────
    @api.get("/v1/health")
    async def health():
        return {"ok": True}

    @api.post("/v1/jobs")
    async def create(request: Request):
        length = request.headers.get("content-length")
        if length and (not length.isdigit() or int(length) > MAX_JSON_BYTES):
            return error(400, "corps trop long")
        raw = await request.body()
        if len(raw) > MAX_JSON_BYTES:
            return error(400, "corps trop long")
        try:
            body = json.loads(raw)
        except ValueError:
            return error(400, "corps JSON illisible")
        if not isinstance(body, dict):
            return error(400, "le corps doit être un objet JSON")
        if set(body) - {"photos", "max_num_features"}:
            return error(400, "champ inconnu")
        for field, lo, hi in (("photos", PHOTOS_MIN, PHOTOS_MAX),
                              ("max_num_features", FEATURES_MIN, FEATURES_MAX)):
            v = body.get(field)
            if field not in body:
                return error(400, f"champ {field} manquant")
            if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
                return error(400, f"{field} hors bornes ({lo} à {hi})")

        def do():
            with mutex:
                now = _now()
                if purge_and_count(now) >= MAX_ACTIVE_JOBS:
                    return None
                job_id = secrets.token_hex(16)
                jobs_.put(job_id, new_record(job_id, body["photos"], body["max_num_features"], now))
                return job_id

        job_id = await run_in_threadpool(do)
        if job_id is None:
            return error(409, "trop de travaux en cours")
        return JSONResponse(status_code=201, content={"job_id": job_id, "state": "created"})

    @api.put("/v1/jobs/{job_id}/inputs/{name}")
    async def put_input(job_id: str, name: str, request: Request):
        if not INPUT_NAME_RE.fullmatch(name):
            return error(400, "nom de fichier refusé")
        ctype = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
        if ctype not in INPUT_TYPES:
            return error(400, "type refusé (image/jpeg ou image/png)")

        def check():
            rec = get_record(job_id)
            if rec is None:
                return 404, "travail inconnu"
            if rec.get("state") != "created":
                return 409, "travail déjà lancé"
            if name not in rec["_inputs"] and len(rec["_inputs"]) >= rec["photos"]:
                return 409, "nombre de photos déclaré déjà atteint"
            return None

        refused = await run_in_threadpool(check)
        if refused:
            return error(*refused)
        length = request.headers.get("content-length")
        if length and length.isdigit() and int(length) > MAX_INPUT_BYTES:
            return error(413, "fichier trop volumineux (25 Mio au plus)")
        chunks, size = [], 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > MAX_INPUT_BYTES:
                return error(413, "fichier trop volumineux (25 Mio au plus)")
            chunks.append(chunk)
        data = b"".join(chunks)
        if not data.startswith(INPUT_TYPES[ctype]):
            return error(400, "type refusé (contenu différent du type annoncé)")

        def store_it():
            with mutex:   # revérifie sous verrou : deux envois simultanés ne dépassent pas le compte
                refused = check()
                if refused:
                    return refused
                store.put_input(job_id, name, data)
                rec = jobs_.get(job_id)
                if name not in rec["_inputs"]:
                    rec["_inputs"].append(name)
                rec["received"] = len(rec["_inputs"])
                jobs_.put(job_id, rec)
                return None

        refused = await run_in_threadpool(store_it)
        if refused:
            return error(*refused)
        return Response(status_code=204)

    @api.post("/v1/jobs/{job_id}/start")
    async def start(job_id: str):
        def do():
            with mutex:
                rec = get_record(job_id)
                if rec is None:
                    return 404, "travail inconnu"
                if rec.get("state") != "created":
                    return 409, "travail déjà lancé"
                if len(rec["_inputs"]) != rec["photos"]:
                    return 409, "nombre de photos différent du nombre déclaré"
                rec.update(state="queued", message="En attente d'un GPU…")
                jobs_.put(job_id, rec)
                try:
                    call_id = store.spawn(job_id, rec["_max_num_features"])
                except Exception:
                    rec.update(state="created", message="En attente des photos.")
                    jobs_.put(job_id, rec)
                    raise
                jobs_.put(CALL_PREFIX + job_id, call_id)
                return None

        refused = await run_in_threadpool(do)
        if refused:
            return error(*refused)
        return JSONResponse(status_code=202, content={"state": "queued"})

    @api.get("/v1/jobs/{job_id}")
    async def state(job_id: str):
        def do():
            rec = get_record(job_id)
            return None if rec is None else public(reconcile(job_id, rec))

        out = await run_in_threadpool(do)
        if out is None:
            return error(404, "travail inconnu")
        return out

    @api.get("/v1/jobs/{job_id}/outputs/{name}")
    async def output(job_id: str, name: str):
        rec = await run_in_threadpool(get_record, job_id)
        if rec is None:
            return error(404, "travail inconnu")
        if rec.get("state") != "done":
            return error(409, "travail non terminé")
        if not OUTPUT_NAME_RE.fullmatch(name):
            return error(404, "fichier inconnu")
        entry = next((o for o in rec.get("outputs") or [] if o.get("name") == name), None)
        if entry is None:
            return error(404, "fichier inconnu")
        return StreamingResponse(store.read_output(job_id, name), media_type="application/octet-stream",
                                 headers={"Content-Length": str(int(entry["size"]))})

    @api.delete("/v1/jobs/{job_id}")
    async def delete(job_id: str):
        def do():
            with mutex:
                rec = get_record(job_id)
                if rec is None:
                    return False
                delete_job(job_id, rec)
                return True

        if not await run_in_threadpool(do):
            return error(404, "travail inconnu")
        return Response(status_code=204)

    return api


class _ModalStore:
    """Accès distants réels (conteneur du serveur)."""

    def __init__(self):
        self.jobs = jobs

    @staticmethod
    def _path(job_id, kind, name=None):
        # job_id et nom déjà validés par les expressions ci-dessus ; revérifiés ici.
        _need(JOB_ID_RE.fullmatch(job_id))
        if name is None:
            return f"/jobs/{job_id}"
        _need((INPUT_NAME_RE if kind == "inputs" else OUTPUT_NAME_RE).fullmatch(name))
        return f"/jobs/{job_id}/{kind}/{name}"

    def put_input(self, job_id, name, data):
        import io

        with work.batch_upload(force=True) as batch:
            batch.put_file(io.BytesIO(data), self._path(job_id, "inputs", name))

    def read_output(self, job_id, name):
        yield from work.read_file(self._path(job_id, "outputs", name))

    def remove_job_files(self, job_id):
        try:
            work.remove_file(self._path(job_id, None), recursive=True)
        except modal.exception.NotFoundError:
            pass

    def spawn(self, job_id, max_num_features):
        return reconstruct.spawn(job_id, max_num_features).object_id

    def call_status(self, call_id):
        call = modal.FunctionCall.from_id(call_id)
        try:
            call.get(timeout=0)
        except modal.exception.FunctionTimeoutError:
            return "failed", "délai de calcul dépassé (2 h)"
        except modal.exception.OutputExpiredError:
            return "failed", "résultat du calcul expiré"
        except TimeoutError:
            return "running", ""
        except (Exception, modal.exception.InputCancellation):
            return "failed", "calcul interrompu"
        return "finished", ""

    def cancel(self, call_id):
        import time

        try:
            modal.FunctionCall.from_id(call_id).cancel(terminate_containers=True)
        except Exception:
            pass
        deadline = time.monotonic() + CANCEL_WAIT_S
        while time.monotonic() < deadline:
            if self.call_status(call_id)[0] != "running":
                return
            time.sleep(1)


@app.server(
    image=server_image,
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

        config = uvicorn.Config(build_api(_ModalStore()), host="0.0.0.0", port=8000,
                                log_level="warning", access_log=False)
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()

    @modal.exit()
    def stop(self):
        self.server.should_exit = True


# ════════════════════════════════════════════════════════════════════════════ calcul (GPU)

class StepFailed(Exception):
    def __init__(self, step, tail=""):
        super().__init__(step)
        self.step, self.tail = step, tail


def run_pipeline(job_id, max_num_features, job_dir, scratch, update, run=None):
    """Commandes de `run_reconstruction` d'atelier-3d, SIFT sur GPU. Rend le dernier état écrit.

    `job_dir` : dossier du travail dans le volume (inputs/ lu, outputs/ écrit) ; `scratch` : disque
    local du conteneur ; `update(**champs)` écrit l'état (lève `Gone` si le travail a disparu) ;
    `run(argv)` → (code, sortie) — remplaçable par les essais.
    """
    import shutil
    import subprocess
    import time
    from pathlib import Path

    if run is None:
        env = {**os.environ, "PATH": OPENMVS_BIN + os.pathsep + os.environ.get("PATH", "")}

        def run(argv):
            r = subprocess.run([str(a) for a in argv], capture_output=True, text=True, env=env)
            return r.returncode, (r.stdout or "") + (r.stderr or "")

    job_dir, scratch = Path(job_dir), Path(scratch)
    images, sparse, dense, txt = (scratch / d for d in ("images", "sparse", "dense", "sparse_txt"))
    for d in (images, sparse, dense, txt):
        d.mkdir(parents=True, exist_ok=True)
    timings = {}
    current = {"step": None, "t0": time.monotonic()}

    def enter(step):
        close()
        current.update(step=step, t0=time.monotonic())
        progress, message = STEPS[step]
        update(step=step, progress=progress, message=message, timings_s=dict(timings))

    def close():
        if current["step"]:
            timings[current["step"]] = round(time.monotonic() - current["t0"], 1)

    def cmd(argv):
        code, out = run(argv)
        if code != 0:
            raise StepFailed(current["step"], out)
        return out

    # Photos : seuls les noms de la liste fermée, fichiers ordinaires.
    src = job_dir / "inputs"
    for p in sorted(src.iterdir()) if src.is_dir() else ():
        if INPUT_NAME_RE.fullmatch(p.name) and p.is_file() and not p.is_symlink():
            shutil.copyfile(p, images / p.name)

    code, out = run(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"])
    gpu = (out.strip().splitlines() or [""])[0][:80] if code == 0 else ""
    update(state="running", progress=2, step=None, message="Préparation des photos…",
           gpu=gpu or None)

    try:
        db = scratch / "db.db"
        enter("feature_extractor")
        cmd(["colmap", "feature_extractor", "--database_path", db, "--image_path", images,
             "--ImageReader.camera_model", "SIMPLE_RADIAL", "--ImageReader.single_camera", "1",
             "--SiftExtraction.use_gpu", "1",
             "--SiftExtraction.max_num_features", max_num_features])
        enter("exhaustive_matcher")
        cmd(["colmap", "exhaustive_matcher", "--database_path", db, "--SiftMatching.use_gpu", "1"])
        enter("mapper")
        cmd(["colmap", "mapper", "--database_path", db, "--image_path", images,
             "--output_path", sparse])
        # Modèle retenu : le plus fourni (`_select_best_sparse_model` d'atelier-3d).
        best, registered = None, -1
        for cand in sorted(d for d in sparse.iterdir() if d.is_dir() and d.name.isdigit()):
            _, analysis = run(["colmap", "model_analyzer", "--path", cand])
            m = re.search(r"Registered images:\s*(\d+)", analysis or "")
            n = int(m.group(1)) if m else 0
            if n > registered:
                best, registered = cand, n
        if best is None:
            raise StepFailed("mapper", "Aucune reconstruction exploitable : trop peu de recouvrement "
                                       "entre les photos, ou scène insuffisamment texturée.")
        cmd(["colmap", "model_converter", "--input_path", best, "--output_path", txt,
             "--output_type", "TXT"])
        update(registered=registered)
        enter("image_undistorter")
        cmd(["colmap", "image_undistorter", "--image_path", images, "--input_path", best,
             "--output_path", dense, "--output_type", "COLMAP"])
        enter("InterfaceCOLMAP")
        scene = dense / "scene.mvs"
        cmd(["InterfaceCOLMAP", "-w", dense, "-i", dense, "-o", scene])
        enter("DensifyPointCloud")
        cmd(["DensifyPointCloud", scene, "-w", dense])
        enter("ReconstructMesh")
        scene_dense = dense / "scene_dense.mvs"
        cmd(["ReconstructMesh", scene_dense, "-w", dense])
        enter("TextureMesh")
        cmd(["TextureMesh", scene_dense, "-m", dense / "scene_dense_mesh.ply", "-w", dense])
        close()
    except StepFailed as exc:
        close()
        return update(state="failed", message="La reconstruction a échoué.", timings_s=dict(timings),
                      error=failure_text(exc.step or "reconstruct", exc.tail),
                      finished_at=_iso(_now()))

    # Sorties : liste fermée de noms, fichiers ordinaires seulement.
    outdir = job_dir / "outputs"
    outdir.mkdir(parents=True, exist_ok=True)
    outputs = []
    candidates = [txt / "cameras.txt", txt / "images.txt"] + sorted(dense.iterdir())
    for p in candidates:
        if OUTPUT_NAME_RE.fullmatch(p.name) and p.is_file() and not p.is_symlink():
            shutil.copyfile(p, outdir / p.name)
            outputs.append({"name": p.name, "size": (outdir / p.name).stat().st_size})
    if not any(o["name"] == "scene_dense_texture.ply" for o in outputs):
        return update(state="failed", message="La reconstruction a échoué.", timings_s=dict(timings),
                      error=failure_text("TextureMesh", "scene_dense_texture.ply absent"),
                      finished_at=_iso(_now()))
    return {"outputs": outputs, "timings_s": timings, "registered": registered}


@app.function(
    image=recon_image,
    gpu=LAB["LAB_GPU"],
    cpu=4,
    memory=16 * 1024,
    timeout=RECONSTRUCT_TIMEOUT_S,
    min_containers=0,
    max_containers=1,
    volumes={WORK_MOUNT: work},
)
def reconstruct(job_id: str, max_num_features: int):
    import shutil
    import tempfile
    from pathlib import Path

    _need(isinstance(job_id, str) and JOB_ID_RE.fullmatch(job_id))
    _need(isinstance(max_num_features, int) and FEATURES_MIN <= max_num_features <= FEATURES_MAX)

    def update(**changes):
        cur = jobs.get(job_id)
        if not isinstance(cur, dict):
            raise Gone()
        cur.update(changes)
        jobs.put(job_id, cur)
        return cur

    work.reload()   # voir les photos déposées par le serveur
    scratch = tempfile.mkdtemp(prefix="recon3d-")
    job_dir = Path(WORK_MOUNT) / "jobs" / job_id
    try:
        result = run_pipeline(job_id, max_num_features, job_dir, scratch, update)
        if result.get("state") == "failed":
            return
        work.commit()   # fichiers de sortie visibles du serveur avant l'état « done »
        outputs = result["outputs"]
        update(state="done", progress=100, step=None, outputs=outputs,
               timings_s=result["timings_s"], registered=result["registered"],
               message=f"Reconstruction terminée : {result['registered']} photo(s) utilisée(s).",
               finished_at=_iso(_now()))
    except Gone:
        return
    except Exception:
        # Erreur imprévue (disque, volume…) : état « failed » à l'étape en cours, texte fixe.
        cur = jobs.get(job_id)
        if isinstance(cur, dict):
            try:
                update(state="failed", message="La reconstruction a échoué.",
                       error=failure_text(cur.get("step") or "reconstruct", "erreur interne du calcul"),
                       finished_at=_iso(_now()))
            except Gone:
                pass
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
