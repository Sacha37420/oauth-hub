"""Opération `runtime` : où en est chaque service chez Modal ? Lecture seule, sans réveiller le GPU.

Deux sources : `modal container list` (un conteneur tourne-t-il, depuis quand) et `modal app logs`
(où en est le démarrage). Les journaux peuvent porter du contenu : ils sont lus ici pour en tirer un
CODE d'une liste fermée, et ne sont ni rendus par l'API, ni écrits au journal de l'exécuteur.

Par service : {"state", "phase", "since", "error"}
- state : `stopped` (aucun conteneur : normal au repos) · `pending` (Modal cherche un GPU) ·
  `starting` (conteneur en marche, modèle pas encore prêt) · `ready` · `running` (conteneur en marche,
  sorte dont les journaux ne disent pas si elle est prête) · `crashed` (dernier démarrage en échec,
  plus aucun conteneur) · `unknown` (journaux illisibles) ;
- phase (state `starting`) : `boot` · `download` · `load` ;
- since : heure de démarrage du conteneur (ISO 8601) ou null ;
- error : `gpu_memory` · `model_files` · `startup_timeout` · `engine_failed` ou null. Avec `starting`,
  c'est l'échec du démarrage PRÉCÉDENT : Modal réessaie.
"""
import re
from datetime import datetime, timedelta, timezone

LOG_WINDOW = "15m"
LOG_TAIL = "400"
STARTUP_MAX_S = 600          # `startup_timeout` des gabarits : au-delà, un conteneur vivant est prêt
CONTAINER_RE = re.compile(r"^ta-[A-Za-z0-9]+$")

# vLLM 0.21 et uvicorn. Un accès servi ou les statistiques du moteur prouvent aussi « prêt » :
# la ligne de démarrage peut être sortie de la fenêtre lue.
READY = ("application startup complete", "uvicorn running on", '" 200 ok', "avg generation throughput")
LOADING = ("starting to load model", "loading safetensors", "loading weights", "model loading took",
           "gpu kv cache size")
DOWNLOADING = ("downloading", "fetching ")
# Dans l'ordre : le premier motif trouvé donne le code (le plus précis d'abord).
FAILURES = (
    ("gpu_memory", ("cuda out of memory", "outofmemoryerror", "no available memory for the cache blocks")),
    ("model_files", ("repositorynotfounderror", "revisionnotfounderror", "gatedrepoerror",
                     "is not a valid model identifier")),
    ("startup_timeout", ("startup timeout", "startup timed out", "failed to start within")),
    ("engine_failed", ("engine core initialization failed", "enginecore failed to start",
                       "enginedeaderror", "enginecore encountered a fatal error",
                       "runner failed with exception")),
)


def _last(text, markers):
    return max(text.rfind(m) for m in markers)


def failure_in(text):
    """Code d'échec APRÈS le dernier signe de bonne marche, sinon None (un arrêt normal après
    2 min sans requête n'est pas une panne)."""
    text = text.lower()
    after = text[_last(text, READY) + 1:]
    return next((code for code, marks in FAILURES if any(m in after for m in marks)), None)


def is_ready(text):
    return _last(text.lower(), READY) >= 0


def phase_in(text):
    text = text.lower()
    if _last(text, LOADING) >= 0:
        return "load"
    return "download" if _last(text, DOWNLOADING) >= 0 else "boot"


def parse_since(value):
    """Heure de `container list` ⇒ datetime en UTC, None si « Pending » ou illisible."""
    try:
        dt = datetime.fromisoformat(str(value).strip())
    except ValueError:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def _out(state, phase=None, since=None, error=None):
    return {"state": state, "phase": phase,
            "since": since.isoformat(timespec="seconds") if since else None, "error": error}


def _logs(ctx, env, name, container=None):
    args = ["app", "logs", name, "-e", env, "--since", LOG_WINDOW, "--tail", LOG_TAIL]
    if container:
        args += ["--container", container]
    res = ctx.modal(args, quiet=True)
    return (res.stdout or "") if res.ok else None


def service_state(ctx, env, svc, containers, now=None):
    name = svc["name"]
    ctx.step(f"logs:{name}")
    if not containers:
        text = _logs(ctx, env, name)
        if text is None:
            return _out("unknown")
        error = failure_in(text)
        return _out("crashed", error=error) if error else _out("stopped")
    started = [(parse_since(c.get("start_time")), str(c.get("container_id") or "")) for c in containers]
    running = [c for c in started if c[0]]
    if not running:
        text = _logs(ctx, env, name)
        return _out("pending", error=failure_in(text) if text else None)
    since, container = max(running)
    if not CONTAINER_RE.match(container):
        return _out("unknown", since=since)
    text = _logs(ctx, env, name, container)
    if text is None:
        return _out("unknown", since=since)
    error = failure_in(text)
    if error:
        return _out("crashed", since=since, error=error)
    if is_ready(text):
        return _out("ready", since=since)
    if svc["kind"] != "chat":
        return _out("running", since=since)
    if (now or datetime.now(timezone.utc)) - since > timedelta(seconds=STARTUP_MAX_S):
        return _out("ready", since=since)
    # Démarrage en cours : le précédent a-t-il échoué ? (Modal relance en boucle.)
    before = _logs(ctx, env, name)
    return _out("starting", phase_in(text), since, failure_in(before) if before else None)
