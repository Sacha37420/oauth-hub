"""Opérations d'un job : check, billing, build, rotate, destroy, runtime (README « Commandes Modal exécutées »).

Chaque opération reçoit un `Ctx` (job, CLI du job, catalogue) et rend le `result` du job, ou lève
`JobFailed(code)`. Rien de la sortie de `modal` ne remonte dans un résultat, sauf les valeurs
attendues (URL vérifiée, clé de proxy de forme wk-/ws-, coût).
"""
import json
import os
import re
from urllib.parse import urlsplit

from .catalogue import InvalidDefinition, service_env, validate_definition
from .runtime import service_state

KEY_ID_RE = re.compile(r"^wk-[A-Za-z0-9]+$")
KEY_SECRET_RE = re.compile(r"^ws-[A-Za-z0-9]+$")
URL_HOST_SUFFIXES = (".modal.run", ".modal.direct")

# Heuristique de `check` (et de l'arrêt d'un service) : voir classify_failure.
AUTH_MARKERS = (
    "autherror", "unauthenticated", "unauthorized", "not authorized", "permission denied",
    "permission_denied", "invalid token", "token is invalid", "invalid credentials",
    "token missing", "token not found", "could not authenticate",
    "token id and secret", "status code 401", "status code 403",
    "http 401", "http 403",
)
NOT_FOUND_MARKERS = ("not found", "notfounderror", "does not exist", "already stopped")


class JobFailed(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


class Ctx:
    def __init__(self, job, cli, catalogue, settings):
        self.job, self.cli, self.catalogue, self.settings = job, cli, catalogue, settings

    def step(self, name):
        self.job.step = name

    def modal(self, args, *, timeout=None, extra_env=None, quiet=False):
        return self.cli.modal(args, op=self.job.op, step=self.job.step, timeout=timeout,
                              extra_env=extra_env, quiet=quiet)


def _output(res):
    return (res.stdout or "") + "\n" + (res.stderr or "")


def classify_failure(res):
    """Échec d'une commande `modal` : jeton refusé ou Modal injoignable ?

    Heuristique (documentée dans le README de l'exécuteur, sortie lue en minuscules) :
    - délai dépassé ⇒ `timeout` ;
    - un marqueur d'authentification (AuthError, UNAUTHENTICATED, unauthorized, permission denied,
      invalid token/credentials, token missing, 401/403…) ⇒ `credential_refused` ;
    - tout le reste (erreur de connexion, DNS, TLS, 5xx, sortie vide…) ⇒ `modal_unavailable`.
      On ne dit « jeton refusé » que sur un signe positif : un doute laisse le jeton enregistré.
    """
    if res.timed_out:
        return "timeout"
    text = _output(res).lower()
    if any(m in text for m in AUTH_MARKERS):
        return "credential_refused"
    return "modal_unavailable"


def _fail_for(res, code):
    if res.timed_out:
        raise JobFailed("timeout")
    raise JobFailed(code)


def _parse_json(text):
    text = (text or "").strip()
    try:
        return json.loads(text)
    except ValueError:
        pass
    # Tolère une ligne parasite avant le JSON (avertissement de la CLI).
    for opener in ("{", "["):
        i = text.find(opener)
        if i >= 0:
            try:
                return json.loads(text[i:])
            except ValueError:
                continue
    return None


# --------------------------------------------------------------------------- check / billing

def op_check(ctx):
    ctx.step("check")
    res = ctx.modal(["token", "info"])
    if res.ok:
        return {}
    raise JobFailed(classify_failure(res))


def op_billing(ctx):
    ctx.step("billing")
    res = ctx.modal(["billing", "summary", "--json"])
    if not res.ok:
        _fail_for(res, "billing_unavailable")
    data = _parse_json(res.stdout)
    try:
        cost = float(data["metered_cost"])
    except (TypeError, KeyError, ValueError):
        raise JobFailed("billing_unavailable")
    if cost != cost or cost < 0:   # NaN ou négatif
        raise JobFailed("billing_unavailable")
    return {"cost_month_usd": cost}


# --------------------------------------------------------------------------- jetons de proxy

def _create_proxy_token(ctx, env):
    ctx.step("proxy_token")
    res = ctx.modal(["workspace", "proxy-tokens", "create", "--name", env, "--json"])
    if not res.ok:
        _fail_for(res, "proxy_token_failed")
    data = _parse_json(res.stdout)
    key_id = data.get("Modal-Key") if isinstance(data, dict) else None
    key_secret = data.get("Modal-Secret") if isinstance(data, dict) else None
    if not (isinstance(key_id, str) and KEY_ID_RE.match(key_id)
            and isinstance(key_secret, str) and KEY_SECRET_RE.match(key_secret)):
        raise JobFailed("proxy_token_failed")
    ctx.cli.extra_secrets.update({key_id, key_secret})
    ctx.job.secrets.update({key_id, key_secret})
    return key_id, key_secret


def _delete_proxy_token(ctx, key_id):
    """Suppression best-effort : un échec est journalisé, jamais fatal."""
    res = ctx.modal(["workspace", "proxy-tokens", "delete", key_id, "-y"])
    if not res.ok:
        ctx.cli.log_step(ctx.job.op, ctx.job.step, ["proxy-tokens", "delete"], "ignored",
                         "suppression de clé en échec, ignorée")
    return res.ok


def _new_scoped_key(ctx, env):
    key_id, key_secret = _create_proxy_token(ctx, env)
    ctx.step("scope")
    res = ctx.modal(["workspace", "proxy-tokens", "allow", key_id, env])
    if not res.ok:
        ctx.step("cleanup")
        _delete_proxy_token(ctx, key_id)
        _fail_for(res, "scope_failed")
    return key_id, key_secret


def _drop_old_key(ctx, old_key_id, new_key_id):
    if old_key_id and old_key_id != new_key_id:
        ctx.step("cleanup")
        _delete_proxy_token(ctx, old_key_id)


# --------------------------------------------------------------------------- build / rotate / destroy

def _services(ctx, payload):
    try:
        return validate_definition(payload["definition"], ctx.catalogue)
    except InvalidDefinition:
        raise JobFailed("invalid_definition")


def _ensure_environment(ctx, env):
    ctx.step("environment")
    res = ctx.modal(["environment", "list", "--json"])
    if not res.ok:
        _fail_for(res, "environment_failed")
    data = _parse_json(res.stdout)
    if not isinstance(data, list):
        raise JobFailed("environment_failed")
    names = {e.get("name") for e in data if isinstance(e, dict)}
    if env in names:
        return
    res = ctx.modal(["environment", "create", env])
    if not res.ok:
        _fail_for(res, "environment_failed")


def _check_url(url):
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    return (parts.scheme == "https" and not parts.username and not parts.password
            and any(host.endswith(s) and len(host) > len(s) for s in URL_HOST_SUFFIXES)
            and not any(c.isspace() for c in url))


def op_build(ctx):
    payload = ctx.job.payload
    services = _services(ctx, payload)
    env = payload["environment"]
    _ensure_environment(ctx, env)
    kinds_dir = os.path.join(ctx.settings.root, "kinds")
    for svc in services:
        ctx.step(f"deploy:{svc['name']}")
        app_file = os.path.join(kinds_dir, svc["kind"], "app.py")
        res = ctx.modal(["deploy", "-e", env, app_file],
                        timeout=ctx.settings.deploy_timeout_for(svc["kind"]),
                        extra_env=service_env(svc, ctx.catalogue))
        if not res.ok:
            _fail_for(res, "deploy_failed")
    endpoints = {}
    geturl = os.path.join(ctx.settings.root, "runner", "geturl.py")
    for svc in services:
        ctx.step(f"url:{svc['name']}")
        res = ctx.cli.python(geturl, op=ctx.job.op, step=ctx.job.step,
                             extra_env={"LAB_SERVICE": svc["name"], "LAB_ENV": env})
        if res.timed_out:
            raise JobFailed("timeout")
        lines = [l.strip() for l in (res.stdout or "").splitlines() if l.strip()]
        url = lines[-1] if (res.code == 0 and lines) else ""
        if not _check_url(url):
            raise JobFailed("url_missing")
        endpoints[svc["name"]] = url
    key_id, key_secret = _new_scoped_key(ctx, env)
    _drop_old_key(ctx, payload.get("key_id"), key_id)
    return {"endpoints": endpoints, "key_id": key_id, "key_secret": key_secret}


def op_rotate(ctx):
    payload = ctx.job.payload
    env = payload["environment"]
    key_id, key_secret = _new_scoped_key(ctx, env)
    _drop_old_key(ctx, payload.get("key_id"), key_id)
    return {"key_id": key_id, "key_secret": key_secret}


def op_destroy(ctx):
    """Arrête chaque service ; une app déjà absente ou arrêtée n'est pas une erreur.

    Échec d'arrêt : `credential_refused`, `modal_unavailable` ou `timeout` (classify_failure) —
    le README n'a pas de code propre à l'arrêt.
    """
    payload = ctx.job.payload
    services = _services(ctx, payload)
    env = payload["environment"]
    for svc in services:
        ctx.step(f"stop:{svc['name']}")
        res = ctx.modal(["app", "stop", svc["name"], "-e", env, "-y"])
        if res.ok:
            continue
        if not res.timed_out and any(m in _output(res).lower() for m in NOT_FOUND_MARKERS):
            continue
        raise JobFailed(classify_failure(res))
    if payload.get("key_id"):
        ctx.step("cleanup")
        _delete_proxy_token(ctx, payload["key_id"])
    return {}


def op_runtime(ctx):
    """État de chaque service chez Modal (runtime.py) : lecture seule, aucun conteneur réveillé."""
    services = _services(ctx, ctx.job.payload)
    env = ctx.job.payload["environment"]
    ctx.step("containers")
    res = ctx.modal(["container", "list", "-e", env, "--json"])
    if not res.ok:
        raise JobFailed(classify_failure(res))
    data = _parse_json(res.stdout)
    if not isinstance(data, list):
        raise JobFailed("modal_unavailable")
    rows = [c for c in data if isinstance(c, dict)]
    return {"services": {s["name"]: service_state(ctx, env, s,
                                                  [c for c in rows if c.get("app_name") == s["name"]])
                         for s in services}}


OPS = {
    "check": op_check,
    "billing": op_billing,
    "build": op_build,
    "rotate": op_rotate,
    "destroy": op_destroy,
    "runtime": op_runtime,
}
