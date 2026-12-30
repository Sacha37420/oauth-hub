"""Appels aux fournisseurs relayés (Mistral, Albert…) : API compatible OpenAI déjà en service.

La clé déposée par l'utilisateur est celle de son compte : elle ne quitte pas oauth-hub. Une app
reçoit à la place un ticket signé, court, qui n'ouvre que le relais de CETTE app pour CET
utilisateur (`views_relay.py`). Aucune branche sur le slug : `api_base`, `chat_models` et
`credential_fields` viennent de la ligne `Provider`.
"""
from __future__ import annotations

import logging

import requests
from django.core import signing

from .models import Provider

logger = logging.getLogger(__name__)

KEY_ID = 'lab-relay'
TICKET_SALT = 'oauth-hub.ai-relay'
TICKET_MAX_AGE_S = 300     # redemandé à chaque appel par `lab_ai` ; couvre ses reprises
CHECK_TIMEOUT_S = 20
CALL_TIMEOUT_S = 50        # sous `LAB_AI_TIMEOUT_S` (55) : l'app reçoit une réponse, pas un silence


def ticket(app: str, sub: str, provider: str) -> str:
    return signing.dumps({'a': app, 's': sub, 'p': provider}, salt=TICKET_SALT)


def read_ticket(value: str) -> dict | None:
    try:
        return signing.loads(value, salt=TICKET_SALT, max_age=TICKET_MAX_AGE_S)
    except signing.BadSignature:
        return None


def _headers(provider: Provider, secret: dict) -> dict:
    return {'Authorization': f"Bearer {secret.get(provider.credential_fields[0], '')}"}


def check(provider: Provider, secret: dict) -> str | None:
    """`None` si le fournisseur accepte la clé, sinon un code. Lit la liste des modèles : gratuit."""
    try:
        resp = requests.get(f'{provider.api_base}/models', headers=_headers(provider, secret),
                            timeout=CHECK_TIMEOUT_S, allow_redirects=False)
    except (requests.RequestException, UnicodeError) as exc:
        logger.warning('Relais %s : vérification impossible (%s).', provider.pk, type(exc).__name__)
        # Une clé non ASCII ne peut pas partir en en-tête : c'est une mauvaise clé.
        return 'credential_refused' if isinstance(exc, (UnicodeError, requests.exceptions.InvalidHeader)) \
            else 'modal_unavailable'
    if resp.status_code == 200:
        return None
    return 'credential_refused' if resp.status_code in (401, 403) else 'modal_unavailable'


def chat(provider: Provider, secret: dict, payload: dict) -> tuple[int, dict | None]:
    """(statut HTTP, corps réduit). Statut 0 : injoignable ; 504 : délai dépassé."""
    status, body = _post(provider, secret, payload)
    fmt = payload.get('response_format')
    if status in (400, 422) and isinstance(fmt, dict) and fmt.get('type') == 'json_schema':
        # Tous les modèles n'acceptent pas un schéma : l'app le met aussi dans ses consignes et
        # relit la réponse, un JSON libre lui suffit.
        status, body = _post(provider, secret, {**payload, 'response_format': {'type': 'json_object'}})
    if status != 200:
        logger.warning('Relais %s : HTTP %s.', provider.pk, status)
        return status, None
    return (200, body) if body is not None else (502, None)


def _post(provider: Provider, secret: dict, payload: dict) -> tuple[int, dict | None]:
    try:
        resp = requests.post(f'{provider.api_base}/chat/completions', json=payload,
                             headers=_headers(provider, secret), timeout=(10, CALL_TIMEOUT_S),
                             allow_redirects=False)
    except requests.Timeout:
        return 504, None
    except requests.RequestException as exc:
        logger.warning('Relais %s : échec %s.', provider.pk, type(exc).__name__)
        return 0, None
    if resp.status_code != 200:
        return resp.status_code, None
    try:
        return 200, _reduced(resp.json())
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        return 200, None


def _reduced(body: dict) -> dict:
    """La forme que lit `lab_ai.chat` : premier choix, contenu en texte, usage."""
    choice = body['choices'][0]
    message = choice['message']
    content = message.get('content')
    if isinstance(content, list):   # contenu en morceaux (texte, réflexion)
        content = ''.join(p.get('text') or '' for p in content
                          if isinstance(p, dict) and p.get('type') == 'text')
    finish = choice.get('finish_reason')
    return {
        'choices': [{
            'index': 0,
            'finish_reason': 'length' if finish == 'model_length' else finish,
            'message': {'role': 'assistant', 'content': content,
                        'tool_calls': message.get('tool_calls') or None},
        }],
        'usage': body.get('usage') or {},
    }
