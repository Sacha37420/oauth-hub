"""POST /api/ai/<app>/relay/v1/chat/completions — l'IA d'une app chez un fournisseur relayé.

Appelée par `lab_ai` (réseau interne) avec ce que `POST /api/ai/<app>/key` lui a remis : le ticket
est dans `Modal-Secret`, l'en-tête que ce client commun envoie à tout point d'accès. Pas de jeton
Keycloak ici : c'est le ticket signé qui dit l'app et l'utilisateur. Choix, clé et fournisseur sont
relus à chaque appel : changer d'avis dans « Mes IA » vaut dès l'appel suivant.
"""
from __future__ import annotations

import threading

from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from . import relay
from .models import UserCredential
from .views_ai import _app_or_404, _choice, _err

# Champs transmis au fournisseur ; `model` est celui du choix de l'utilisateur, jamais de l'app.
FIELDS = ('messages', 'tools', 'tool_choice', 'response_format', 'max_tokens', 'temperature')
# gunicorn n'a que 8 fils : le relais, lent, n'en prend jamais plus de la moitié.
_slots = threading.BoundedSemaphore(4)


class RelayChatView(APIView):

    authentication_classes: list = []
    permission_classes = [AllowAny]

    def post(self, request, app: str):
        claims = relay.read_ticket(request.headers.get('Modal-Secret', ''))
        if claims is None or claims.get('a') != app:
            return _err(403, 'forbidden')
        definition = _app_or_404(app)
        choice = _choice(definition, claims['s']) if definition else None
        cred = UserCredential.objects.filter(
            provider=choice.provider, owner_sub=claims['s'], refused=False).first() \
            if choice and choice.provider_id == claims['p'] else None
        if cred is None:
            return _err(409, 'not_ready')
        body = request.data if isinstance(request.data, dict) else {}
        if not isinstance(body.get('messages'), list) or not body['messages']:
            return _err(400, 'invalid', field='messages')
        payload = {k: body[k] for k in FIELDS if body.get(k) is not None}
        payload['model'] = choice.model
        if not _slots.acquire(blocking=False):
            return _err(503, 'busy')
        try:
            status, result = relay.chat(choice.provider, cred.secret, payload)
        finally:
            _slots.release()
        if status == 200:
            return Response(result)
        if status == 401:
            UserCredential.objects.filter(pk=cred.pk).update(refused=True)
        # 429 (quota par minute) et 503 : `lab_ai` patiente et réessaie sur un 503.
        return _err(503 if status in (429, 503) else 504 if status == 504 else 502, 'modal_unavailable')
