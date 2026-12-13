"""Catalogue fermé des modèles et validation d'une définition d'app (README « Format du catalogue »).

Validation stricte : tout champ inconnu, manquant ou hors forme est un refus. Le catalogue est la
seule source des paramètres d'un déploiement ; la définition reçue du backend ne fait que choisir
des identifiants du catalogue et nommer des services.
"""
import json
import re

MODEL_ID_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{0,62}$")
SERVICE_RE = re.compile(r"^[a-z][a-z0-9-]{0,30}$")
HF_REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}/[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$")
REVISION_RE = re.compile(r"^[0-9a-f]{40}$")
PARSER_RE = re.compile(r"^[a-z0-9_]{1,40}$")
# Sorte `recon3d` (contrat atelier-3d-modal v1, I1) : image CUDA épinglée par empreinte, versions de
# COLMAP et d'OpenMVS ; ni dépôt Hugging Face, ni taille de modèle.
CUDA_BASE_RE = re.compile(r"^nvidia/cuda:[0-9][0-9a-z.-]*@sha256:[0-9a-f]{64}$")
COLMAP_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
OPENMVS_RE = re.compile(r"^v[0-9]+\.[0-9]+\.[0-9]+$")
RECON3D_FIELDS = {"kind", "gpu", "cuda_base", "colmap", "openmvs", "license", "label"}
# `title` d'une définition (contrat I1.4 v7) : nom lisible, jamais utilisé pour déployer.
TITLE_MAX = 60
TITLE_FORBIDDEN = re.compile(r"[<>\x00-\x1f\x7f]")

KINDS = ("chat", "ocr", "image", "recon3d")
GPUS = ("L4", "cpu")
BASE_FIELDS = {"kind", "gpu", "hf_repo", "revision", "size_b", "license", "label"}
MAX_SIZE_B = 8


class CatalogueError(ValueError):
    pass


class InvalidDefinition(ValueError):
    pass


def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _nonempty_str(v, maxlen=200):
    return isinstance(v, str) and 0 < len(v.strip()) and len(v) <= maxlen


def validate_model(model_id, m):
    if not isinstance(model_id, str) or not MODEL_ID_RE.match(model_id):
        raise CatalogueError(f"identifiant de modèle invalide : {model_id!r}")
    if not isinstance(m, dict):
        raise CatalogueError(f"{model_id} : pas un objet")
    kind = m.get("kind")
    if kind not in KINDS:
        raise CatalogueError(f"{model_id} : kind invalide")
    if kind == "recon3d":
        _validate_recon3d(model_id, m)
        return
    allowed = set(BASE_FIELDS)
    if kind == "chat":
        allowed |= {"tool_call_parser", "max_model_len"}
    elif kind == "ocr":
        allowed |= {"max_model_len"}
    keys = set(m)
    if keys - allowed:
        raise CatalogueError(f"{model_id} : champ(s) non permis {sorted(keys - allowed)}")
    if allowed - keys:
        raise CatalogueError(f"{model_id} : champ(s) manquant(s) {sorted(allowed - keys)}")
    if m["gpu"] not in GPUS:
        raise CatalogueError(f"{model_id} : gpu invalide")
    if not isinstance(m["hf_repo"], str) or not HF_REPO_RE.match(m["hf_repo"]):
        raise CatalogueError(f"{model_id} : hf_repo invalide")
    if not isinstance(m["revision"], str) or not REVISION_RE.match(m["revision"]):
        raise CatalogueError(f"{model_id} : revision doit être un sha git de 40 caractères hexadécimaux")
    if not _is_number(m["size_b"]) or not (0 < m["size_b"] <= MAX_SIZE_B):
        raise CatalogueError(f"{model_id} : size_b hors ]0, {MAX_SIZE_B}]")
    if not _nonempty_str(m["license"], 80) or not _nonempty_str(m["label"], 200):
        raise CatalogueError(f"{model_id} : license ou label invalide")
    if "tool_call_parser" in m and (not isinstance(m["tool_call_parser"], str)
                                    or not PARSER_RE.match(m["tool_call_parser"])):
        raise CatalogueError(f"{model_id} : tool_call_parser invalide")
    if "max_model_len" in m:
        v = m["max_model_len"]
        if not isinstance(v, int) or isinstance(v, bool) or not (256 <= v <= 262144):
            raise CatalogueError(f"{model_id} : max_model_len invalide")


def _validate_recon3d(model_id, m):
    keys = set(m)
    if keys != RECON3D_FIELDS:
        raise CatalogueError(f"{model_id} : champs attendus {sorted(RECON3D_FIELDS)}")
    if m["gpu"] != "L4":
        raise CatalogueError(f"{model_id} : gpu doit être L4")
    for field, rx in (("cuda_base", CUDA_BASE_RE), ("colmap", COLMAP_RE), ("openmvs", OPENMVS_RE)):
        if not isinstance(m[field], str) or not rx.match(m[field]):
            raise CatalogueError(f"{model_id} : {field} invalide")
    if not _nonempty_str(m["license"], 80) or not _nonempty_str(m["label"], 200):
        raise CatalogueError(f"{model_id} : license ou label invalide")


def validate_catalogue(data):
    if not isinstance(data, dict) or set(data) != {"version", "models"}:
        raise CatalogueError("le catalogue doit avoir exactement les clés version et models")
    if data["version"] != 1 or isinstance(data["version"], bool):
        raise CatalogueError("version de catalogue non prise en charge")
    models = data["models"]
    if not isinstance(models, dict) or not models:
        raise CatalogueError("models doit être un objet non vide")
    for model_id, m in models.items():
        validate_model(model_id, m)
    return data


def load_catalogue(path):
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    return validate_catalogue(data)


def validate_definition(definition, catalogue):
    """Revalide une définition d'app. Rend la liste des services [{"name","kind","model"}].

    `title` (facultatif, I1.4 v7) est vérifié puis ignoré : il ne paramètre aucun déploiement.
    """
    if not isinstance(definition, dict):
        raise InvalidDefinition("clés de la définition")
    keys = set(definition)
    if keys != {"version", "provider", "services"} and keys != {"version", "provider", "services", "title"}:
        raise InvalidDefinition("clés de la définition")
    if "title" in definition:
        t = definition["title"]
        if not isinstance(t, str) or not t.strip() or len(t.strip()) > TITLE_MAX or TITLE_FORBIDDEN.search(t):
            raise InvalidDefinition("title")
    if definition["version"] != 1 or isinstance(definition["version"], bool):
        raise InvalidDefinition("version")
    if definition["provider"] != "modal":
        raise InvalidDefinition("provider")
    services = definition["services"]
    if not isinstance(services, list) or not (1 <= len(services) <= 3):
        raise InvalidDefinition("services : 1 à 3")
    models = catalogue["models"]
    seen = set()
    out = []
    for s in services:
        if not isinstance(s, dict) or set(s) != {"name", "kind", "model"}:
            raise InvalidDefinition("clés d'un service")
        name, kind, model = s["name"], s["kind"], s["model"]
        if not isinstance(name, str) or not SERVICE_RE.match(name) or name in seen:
            raise InvalidDefinition("nom de service")
        seen.add(name)
        if not isinstance(model, str) or model not in models:
            raise InvalidDefinition("modèle hors catalogue")
        if kind != models[model]["kind"]:
            raise InvalidDefinition("kind différent de celui du catalogue")
        out.append({"name": name, "kind": kind, "model": model})
    return out


def service_env(service, catalogue):
    """Variables LAB_* posées pour `modal deploy` d'un service (seul paramétrage des gabarits)."""
    m = catalogue["models"][service["model"]]
    if m["kind"] == "recon3d":   # I2 : exactement ces six variables
        return {
            "LAB_SERVICE": service["name"],
            "LAB_MODEL_ID": service["model"],
            "LAB_GPU": m["gpu"],
            "LAB_CUDA_BASE": m["cuda_base"],
            "LAB_COLMAP": m["colmap"],
            "LAB_OPENMVS": m["openmvs"],
        }
    return {
        "LAB_SERVICE": service["name"],
        "LAB_MODEL_ID": service["model"],
        "LAB_HF_REPO": m["hf_repo"],
        "LAB_HF_REVISION": m["revision"],
        "LAB_GPU": m["gpu"],
        "LAB_TOOL_CALL_PARSER": m.get("tool_call_parser", ""),
        "LAB_MAX_MODEL_LEN": str(m.get("max_model_len", "")),
    }
