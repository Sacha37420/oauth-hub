"""Client de l'exécuteur interne d'un fournisseur « clés fixes » (I2, `modal/README.md`).

Le jeton du compte de l'utilisateur part dans le corps de `POST /jobs`, sur le pont interne
partagé avec l'exécuteur seul ; il n'est jamais journalisé ici. Aucun texte d'exception
`requests` n'est relayé (il peut porter l'URL et les en-têtes) : seulement un code fixe.
"""
from __future__ import annotations

import logging
import time

import requests
from django.conf import settings

logger = logging.getLogger(__name__)

TIMEOUT_S = 5
PENDING = ('queued', 'running')


class RunnerError(Exception):
    """`code` : `queue_full` ou `runner_unavailable`."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _conf(runner: str) -> dict:
    conf = settings.OAUTH_HUB_RUNNERS.get(runner)
    if not conf or not settings.OAUTH_HUB_RUNNER_KEY:
        raise RunnerError('runner_unavailable')
    return conf


def _headers() -> dict:
    return {'X-Runner-Key': settings.OAUTH_HUB_RUNNER_KEY}


def submit(runner: str, payload: dict) -> str:
    conf = _conf(runner)
    try:
        resp = requests.post(f"{conf['url']}/jobs", json=payload, headers=_headers(), timeout=TIMEOUT_S)
    except requests.RequestException as exc:
        logger.warning("Exécuteur '%s' injoignable (%s).", runner, type(exc).__name__)
        raise RunnerError('runner_unavailable') from None
    if resp.status_code == 429:
        raise RunnerError('queue_full')
    if resp.status_code != 202:
        logger.warning("Exécuteur '%s' : POST /jobs a rendu %s.", runner, resp.status_code)
        raise RunnerError('runner_unavailable')
    try:
        return str(resp.json()['job_id'])
    except (ValueError, KeyError, TypeError):
        raise RunnerError('runner_unavailable') from None


def status(runner: str, job_id: str) -> dict | None:
    """L'état du job ; `None` si l'exécuteur ne le connaît pas (oublié, redémarré)."""
    conf = _conf(runner)
    try:
        resp = requests.get(f"{conf['url']}/jobs/{job_id}", headers=_headers(), timeout=TIMEOUT_S)
    except requests.RequestException as exc:
        logger.warning("Exécuteur '%s' injoignable (%s).", runner, type(exc).__name__)
        raise RunnerError('runner_unavailable') from None
    if resp.status_code == 404:
        return None
    if resp.status_code != 200:
        raise RunnerError('runner_unavailable')
    try:
        data = resp.json()
    except ValueError:
        raise RunnerError('runner_unavailable') from None
    if not isinstance(data, dict) or data.get('state') not in (*PENDING, 'succeeded', 'failed'):
        raise RunnerError('runner_unavailable')
    return data


def forget(runner: str, job_id: str) -> None:
    """Fait oublier le job (et son résultat, qui peut porter une clé) à l'exécuteur."""
    try:
        requests.delete(f"{_conf(runner)['url']}/jobs/{job_id}", headers=_headers(), timeout=TIMEOUT_S)
    except (requests.RequestException, RunnerError):
        pass  # oublié de lui-même 15 min après sa fin


def wait(runner: str, job_id: str, timeout_s: float, interval_s: float = 0.5) -> dict | None:
    """Attend la fin d'un job court (check, rotate). `None` si le délai passe."""
    deadline = time.monotonic() + timeout_s
    while True:
        data = status(runner, job_id)
        if data is None:
            raise RunnerError('runner_unavailable')
        if data['state'] not in PENDING:
            return data
        if time.monotonic() >= deadline:
            return None
        time.sleep(interval_s)
