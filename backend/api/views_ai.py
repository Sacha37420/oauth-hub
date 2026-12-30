"""IA par fournisseur « clés fixes » (chantier modal-ia, contrat I1.3 à I1.5).

Trois publics :

  Utilisateur        dépose le jeton de SON compte chez le fournisseur (`/api/keys/`), active
                     l'IA d'une app dans ce compte (`/api/ai/…`). Écritures : interface
                     d'oauth-hub seulement — sauf `rotate`, que le frontend de l'app concernée
                     peut aussi demander pour l'utilisateur lui-même (I1.3, v6).
  Compte de service  d'une app (`OAUTH_HUB_AI_APPS`) : enregistre la définition de SON app
  d'une app          (I1.4) ; obtient la clé de SON app au nom d'un utilisateur qui l'a activée.
  Frontend d'une app obtient, pour l'utilisateur lui-même, la clé de CETTE app (I1.5).

Ce que ces vues ne font jamais : rendre le jeton du compte ou un `key_secret` ailleurs que dans
la réponse de `POST /api/ai/<app>/key` ; mettre en cache un droit ou une clé ; journaliser un
secret ou un texte d'exception. Aucune branche sur le slug d'un fournisseur : `kind`, `runner`,
`endpoint_host_suffixes` et `auth_scheme` viennent de la ligne `Provider`.
"""
from __future__ import annotations

import logging
import re
from datetime import timedelta
from urllib.parse import urlparse

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from . import catalogue, relay, runner
from .models import Activation, AiChoice, AppDefinition, KeyHandoff, Provider, UserCredential
from .permissions import LabUserOnly, WritableFromHubOnly

logger = logging.getLogger(__name__)

APP_RE = re.compile(r'^[a-z][a-z0-9-]{0,62}$')
MAX_FIELD = 512
MAX_LABEL = 120
CHECK_WAIT_S = 40
ROTATE_WAIT_S = 60
RUNTIME_MAX_AGE_S = 15     # un relevé d'état plus récent est rendu tel quel
MAX_PENDING_JOBS = 4  # au-delà, l'exécuteur rend lui-même 429 (sa file)

KEYS_URL = '/oauth-hub/keys'
AI_URL = '/oauth-hub/ai'

DETAILS = {
    'not_found': "Introuvable.",
    'forbidden': "Ce client n'a pas accès à cette ressource.",
    'invalid': "Requête invalide.",
    'credential_refused': "Modal refuse ce jeton.",
    'not_configured': "Aucun jeton de compte enregistré : déposez-le dans « Mes clés ».",
    'budget_reached': "Crédit Modal du mois presque épuisé.",
    'busy': "Une opération est déjà en cours sur votre compte : attendez qu'elle se termine.",
    'queue_full': "File d'attente pleine : réessayez dans quelques minutes.",
    'not_ready': "L'IA de cette application n'est pas activée pour ce compte.",
    'runner_unavailable': "Le service de déploiement est indisponible : réessayez plus tard.",
    'modal_unavailable': "Le fournisseur ne répond pas : réessayez plus tard.",
}


def _err(status: int, code: str, **extra) -> Response:
    # « Modal refuse ce jeton. » / « Crédit Modal… » : phrases fixes du contrat (I1.3, I1.5).
    return Response({'detail': DETAILS[code], 'code': code, **extra}, status=status)


def _no_store(resp: Response) -> Response:
    resp['Cache-Control'] = 'no-store'
    return resp


def _log(kind: str, provider: str, *, app: str = '', uid: str = '', azp: str = '',
         ok: bool, code: str = '') -> None:
    KeyHandoff.objects.create(kind=kind, provider=provider, app=app, owner_uid=uid,
                              azp=azp, ok=ok, code=code)
    logger.info("IA %s %s app=%s uid=%s azp=%s ok=%s code=%s",
                kind, provider, app or '-', uid or '-', azp or '-', ok, code or '-')


def _static_providers():
    return Provider.objects.filter(kind=Provider.KIND_STATIC_KEYS, enabled=True)


def _models_for(slug: str) -> dict:
    provider = _static_providers().filter(pk=slug).first()
    return catalogue.load(provider.runner) if provider and provider.runner else {}


def _definition(app: str) -> AppDefinition | None:
    return (AppDefinition.objects.select_related('provider')
            .filter(app=app, provider__kind=Provider.KIND_STATIC_KEYS, provider__enabled=True)
            .order_by('provider_id').first())


def _runner_definition(definition: AppDefinition) -> dict:
    """Définition envoyée à l'exécuteur : il refuse tout champ qui ne sert pas à déployer."""
    return {k: v for k, v in definition.definition.items() if k != 'alternatives'}


def _alternatives(definition: AppDefinition) -> list[Provider]:
    """Fournisseurs relayés que cette app admet, dans l'ordre de sa définition."""
    slugs = definition.definition.get('alternatives') or []
    found = {p.pk: p for p in _static_providers().filter(pk__in=slugs) if p.is_relay}
    return [found[s] for s in slugs if s in found]


def _choice(definition: AppDefinition, sub: str) -> AiChoice | None:
    """Le choix de l'utilisateur, s'il est toujours admis par l'app et le lab."""
    choice = AiChoice.objects.select_related('provider').filter(app=definition.app, owner_sub=sub).first()
    return choice if choice and choice.provider in _alternatives(definition) else None


def _token(cred: UserCredential, provider: Provider) -> dict:
    secret = cred.secret
    return {field: secret.get(field, '') for field in provider.credential_fields}


def _environment(app: str) -> str:
    return f'lab-{app}'


# ── Consommation du mois (D3-c) ───────────────────────────────────────────────

def _refresh_billing(cred: UserCredential | None, provider: Provider) -> None:
    """Relève la consommation du compte, au plus une fois par heure, sans jamais attendre.

    Un relevé est un job de l'exécuteur : on récupère ici le résultat du précédent et on en
    lance un nouveau si le dernier a plus d'une heure. Exécuteur indisponible ⇒ rien ne change.
    """
    if cred is None or not provider.runner:
        return
    try:
        if cred.billing_job_id:
            data = runner.status(provider.runner, cred.billing_job_id)
            if data is not None and data['state'] in runner.PENDING:
                return
            if data is not None and data['state'] == 'succeeded':
                cost = (data.get('result') or {}).get('cost_month_usd')
                if isinstance(cost, (int, float)) and not isinstance(cost, bool):
                    cred.cost_month_usd = float(cost)
            # Échec ou job perdu : on garde le dernier relevé, et on n'y revient que dans une heure.
            cred.cost_at = timezone.now()
            runner.forget(provider.runner, cred.billing_job_id)
            cred.billing_job_id = ''
            cred.save(update_fields=['cost_month_usd', 'cost_at', 'billing_job_id', 'updated_at'])
            return
        max_age = timedelta(seconds=settings.OAUTH_HUB_BILLING_MAX_AGE_S)
        if cred.cost_at is None or timezone.now() - cred.cost_at >= max_age:
            job = runner.submit(provider.runner, {'op': 'billing', 'token': _token(cred, provider)})
            cred.billing_job_id = job
            cred.save(update_fields=['billing_job_id', 'updated_at'])
    except runner.RunnerError:
        return


def _over_budget(cred: UserCredential | None, provider: Provider) -> bool:
    cap = (settings.OAUTH_HUB_RUNNERS.get(provider.runner) or {}).get('cap_usd')
    return bool(cred and cred.cost_month_usd is not None and cap is not None
                and cred.cost_month_usd >= cap)


def _budget_error(cred: UserCredential, provider: Provider) -> Response:
    cap = settings.OAUTH_HUB_RUNNERS[provider.runner]['cap_usd']
    return _err(409, 'budget_reached', cost_month_usd=cred.cost_month_usd, cap_usd=cap)


# ── Suivi des jobs de construction / arrêt ────────────────────────────────────

def _valid_endpoints(result_endpoints, definition: dict, provider: Provider) -> dict | None:
    """Une URL de base `https://` par service déclaré, sur un hôte admis par le fournisseur."""
    names = [s['name'] for s in definition['services']]
    if not isinstance(result_endpoints, dict) or set(result_endpoints) != set(names):
        return None
    suffixes = tuple(provider.endpoint_host_suffixes or [])
    out = {}
    for name in names:
        url = result_endpoints[name]
        if not isinstance(url, str):
            return None
        parsed = urlparse(url)
        host = (parsed.hostname or '').lower()
        if (parsed.scheme != 'https' or not suffixes or not host.endswith(suffixes)
                or parsed.username or parsed.password or parsed.query or parsed.fragment
                or parsed.path not in ('', '/')):
            return None
        out[name] = url.rstrip('/')
    return out


def _sync(act: Activation | None) -> Activation | None:
    """Reporte sur l'activation l'issue du job en cours. Rend `None` si elle a été supprimée."""
    if act is None or not act.job_op or not act.job_id:
        return act
    provider = act.provider
    try:
        data = runner.status(provider.runner, act.job_id)
    except runner.RunnerError:
        return act  # exécuteur indisponible : on réessaiera à la prochaine lecture
    if data is not None and data['state'] in runner.PENDING:
        return act
    op, ok = act.job_op, data is not None and data['state'] == 'succeeded'
    code = '' if ok else ((data or {}).get('error_code') or 'runner_lost')
    if op == 'build':
        definition = AppDefinition.objects.filter(app=act.app, provider=provider).first()
        result = (data or {}).get('result') or {}
        endpoints = _valid_endpoints(result.get('endpoints'), definition.definition, provider) \
            if ok and definition else None
        key_id, key_secret = result.get('key_id'), result.get('key_secret')
        if ok and endpoints is not None and isinstance(key_id, str) and key_id \
                and isinstance(key_secret, str) and key_secret:
            act.state, act.error_code = Activation.READY, None
            act.endpoints, act.key_id, act.key_secret = endpoints, key_id, key_secret
        else:
            ok, code = False, code or 'url_missing'
            act.state, act.error_code = Activation.ERROR, code
            act.endpoints, act.key_id, act.key_secret = {}, '', ''
        act.job_op = ''
        act.save()
    elif op == 'destroy':
        if ok:
            act.delete()
        else:
            act.state, act.error_code, act.job_op = Activation.ERROR, code, ''
            act.save()
    if data is not None:
        runner.forget(provider.runner, act.job_id)
    _log(op, provider.pk, app=act.app, uid=act.owner_uid, ok=ok, code=code)
    return None if (op == 'destroy' and ok) else act


def _user_has_pending_job(sub: str) -> bool:
    for act in Activation.objects.select_related('provider').filter(owner_sub=sub).exclude(job_op=''):
        if _sync(act) is not None and act.job_op:
            return True
    return False


def _not_ready_state(act: Activation | None) -> str | None:
    """`state` d'un 409 `not_ready` (contrat v7.1). Une activation `ready`/`outdated` qui ne peut
    pas servir est en transition (job en cours : mise à jour, rotation…) : on rend `building`,
    jamais `ready`, que les apps liraient comme « pas activée »."""
    if act is None:
        return None
    if act.state in (Activation.READY, Activation.OUTDATED):
        return Activation.BUILDING
    return act.state


def _activation_payload(act: Activation | None, definition: AppDefinition) -> dict | None:
    if act is None:
        return None
    return {
        'state': act.state,
        'endpoints': act.endpoints or {},
        'key_id': act.key_id or None,
        'updated_at': act.updated_at.isoformat() if act.updated_at else None,
        'error_code': act.error_code,
        'outdated': act.state == Activation.OUTDATED or (
            bool(act.definition_sha256) and act.definition_sha256 != definition.sha256),
    }


# ══════════════════════════════════════════════════════════════════════════════
# I1.3 — « Mes clés »
# ══════════════════════════════════════════════════════════════════════════════

class KeysView(APIView):
    """GET /api/keys/ — mes clés de compte, sans jamais les rendre."""

    def get(self, request):
        out = []
        for provider in _static_providers():
            cred = UserCredential.objects.filter(provider=provider, owner_sub=request.user.sub).first()
            _refresh_billing(cred, provider)
            conf = settings.OAUTH_HUB_RUNNERS.get(provider.runner) or {}
            out.append({
                'provider': provider.pk,
                'display_name': provider.display_name,
                'credential_fields': list(provider.credential_fields),
                'credential': {
                    'configured': cred is not None,
                    'label': cred.label if cred else '',
                    'updated_at': cred.updated_at.isoformat() if cred else None,
                },
                'cost_month_usd': cred.cost_month_usd if cred else None,
                'cost_at': cred.cost_at.isoformat() if cred and cred.cost_at else None,
                'cap_usd': conf.get('cap_usd'),
                'credit_usd': conf.get('credit_usd'),
                **({'refused': bool(cred and cred.refused)} if provider.is_relay else {}),
            })
        return Response(out)


class CredentialView(APIView):
    """PUT|DELETE /api/keys/<slug>/credential/ — écriture seule, depuis l'interface d'oauth-hub."""

    permission_classes = [IsAuthenticated, LabUserOnly, WritableFromHubOnly]

    def put(self, request, slug: str):
        provider = _static_providers().filter(pk=slug).first()
        if provider is None or not (provider.runner or provider.is_relay):
            return _err(404, 'not_found')
        body = request.data if isinstance(request.data, dict) else None
        if body is None:
            return _err(400, 'invalid', field='body')
        fields = list(provider.credential_fields)
        for key in body:
            if key not in fields and key != 'label':
                return _err(400, 'invalid', field=str(key)[:64])
        values = {}
        for field in fields:
            value = body.get(field)
            if not isinstance(value, str) or not value.strip() or len(value) > MAX_FIELD:
                return _err(400, 'invalid', field=field)
            values[field] = value.strip()
        label = body.get('label', '')
        if not isinstance(label, str) or len(label) > MAX_LABEL:
            return _err(400, 'invalid', field='label')

        user = request.user
        if provider.is_relay:
            code = relay.check(provider, values)
            if code:
                _log('credential_put', provider.pk, uid=user.uid, azp=user.client_id, ok=False, code=code)
                return Response({'code': code, 'detail': f'{provider.display_name} refuse cette clé.'
                                 if code == 'credential_refused' else DETAILS['modal_unavailable']},
                                status=400 if code == 'credential_refused' else 503)
            return self._save(user, provider, values, label)
        if _user_has_pending_job(user.sub):
            return _err(409, 'busy')
        # Vérifié chez le fournisseur AVANT tout enregistrement : refusé ⇒ rien n'est gardé.
        try:
            job = runner.submit(provider.runner, {'op': 'check', 'token': values})
            data = runner.wait(provider.runner, job, CHECK_WAIT_S)
        except runner.RunnerError as exc:
            _log('credential_put', provider.pk, uid=user.uid, azp=user.client_id, ok=False, code=exc.code)
            return _err(429 if exc.code == 'queue_full' else 503, exc.code)
        if data is None:
            _log('credential_put', provider.pk, uid=user.uid, azp=user.client_id, ok=False, code='timeout')
            return _err(503, 'runner_unavailable')
        runner.forget(provider.runner, job)
        if data['state'] != 'succeeded':
            code = data.get('error_code') or 'modal_unavailable'
            _log('credential_put', provider.pk, uid=user.uid, azp=user.client_id, ok=False, code=code)
            if code == 'credential_refused':
                return _err(400, 'credential_refused')
            return _err(503, 'modal_unavailable')
        return self._save(user, provider, values, label)

    @staticmethod
    def _save(user, provider: Provider, values: dict, label: str) -> Response:
        cred = UserCredential.objects.filter(provider=provider, owner_sub=user.sub).first() \
            or UserCredential(provider=provider, owner_sub=user.sub)
        cred.owner_uid, cred.owner_email, cred.label = user.uid, user.email, label.strip()
        cred.secret, cred.refused = values, False
        # Un autre compte peut avoir été déposé : la consommation relevée n'est plus la sienne.
        cred.cost_month_usd, cred.cost_at, cred.billing_job_id = None, None, ''
        cred.save()
        _log('credential_put', provider.pk, uid=user.uid, azp=user.client_id, ok=True)
        return _no_store(Response({
            'provider': provider.pk, 'configured': True, 'label': cred.label,
            'updated_at': cred.updated_at.isoformat(),
        }))

    def delete(self, request, slug: str):
        UserCredential.objects.filter(
            provider_id=slug, provider__kind=Provider.KIND_STATIC_KEYS, owner_sub=request.user.sub,
        ).delete()
        return Response(status=204)


# ══════════════════════════════════════════════════════════════════════════════
# I1.3 — « Mes IA »
# ══════════════════════════════════════════════════════════════════════════════

def _app_or_404(app: str) -> AppDefinition | None:
    return _definition(app) if APP_RE.match(app or '') else None


def _choice_payload(definition: AppDefinition, sub: str) -> dict | None:
    """`None` : l'app n'admet que le fournisseur de sa définition."""
    alternatives = _alternatives(definition)
    if not alternatives:
        return None
    choice = _choice(definition, sub)
    creds = {c.provider_id: c for c in UserCredential.objects.filter(owner_sub=sub, provider__in=alternatives)}
    return {
        'provider': choice.provider_id if choice else definition.provider_id,
        'model': choice.model if choice else None,
        'options': [{
            'provider': p.pk, 'display_name': p.display_name, 'models': p.chat_models,
            'configured': p.pk in creds, 'refused': p.pk in creds and creds[p.pk].refused,
        } for p in alternatives],
    }


class ChoiceView(APIView):
    """PUT /api/ai/<app>/choice {"provider", "model"?} — quel fournisseur sert cette app pour moi.

    Le fournisseur de la définition ⇒ le choix est effacé (retour à l'`Activation`). Un
    fournisseur relayé peut être choisi avant d'avoir déposé sa clé : la remise de clé
    répond alors `not_ready`.
    """

    permission_classes = [IsAuthenticated, LabUserOnly, WritableFromHubOnly]

    def put(self, request, app: str):
        definition = _app_or_404(app)
        if definition is None:
            return _err(404, 'not_found')
        body = request.data if isinstance(request.data, dict) else {}
        slug, user = body.get('provider'), request.user
        if slug == definition.provider_id:
            AiChoice.objects.filter(app=app, owner_sub=user.sub).delete()
        else:
            provider = next((p for p in _alternatives(definition) if p.pk == slug), None)
            if provider is None:
                return _err(400, 'invalid', field='provider')
            ids = [m['id'] for m in provider.chat_models]
            model = body.get('model') or ids[0]
            if model not in ids:
                return _err(400, 'invalid', field='model')
            AiChoice.objects.update_or_create(
                app=app, owner_sub=user.sub, defaults={'provider': provider, 'model': model})
        _log('choice', slug, app=app, uid=user.uid, azp=user.client_id, ok=True)
        return Response(_choice_payload(definition, user.sub))


class AiListView(APIView):
    """GET /api/ai/ — une ligne par app qui a déclaré une IA, activée ou non par moi."""

    def get(self, request):
        out = []
        defs = (AppDefinition.objects.select_related('provider')
                .filter(provider__kind=Provider.KIND_STATIC_KEYS, provider__enabled=True)
                .order_by('app', 'provider_id'))
        models_by_runner: dict[str, dict] = {}
        for definition in defs:
            provider = definition.provider
            models = models_by_runner.setdefault(provider.runner, catalogue.load(provider.runner))
            act = _sync(Activation.objects.select_related('provider').filter(
                provider=provider, app=definition.app, owner_sub=request.user.sub).first())
            out.append({
                'app': definition.app,
                # I1.4 v7 : nom lisible déclaré par l'app, sinon son identifiant.
                'title': definition.definition.get('title') or definition.app,
                'provider': provider.pk,
                'services': [{
                    'name': s['name'], 'kind': s['kind'], 'model': s['model'],
                    'gpu': (models.get(s['model']) or {}).get('gpu'),
                } for s in definition.definition['services']],
                'activation': _activation_payload(act, definition),
                'choice': _choice_payload(definition, request.user.sub),
            })
        return Response(out)


class ActivateView(APIView):
    """POST|DELETE /api/ai/<app>/activate — construire / arrêter l'IA de l'app dans mon compte."""

    permission_classes = [IsAuthenticated, LabUserOnly, WritableFromHubOnly]

    def post(self, request, app: str):
        definition = _app_or_404(app)
        if definition is None:
            return _err(404, 'not_found')
        provider, user = definition.provider, request.user
        cred = UserCredential.objects.filter(provider=provider, owner_sub=user.sub).first()
        if cred is None:
            return _err(409, 'not_configured', manage_url=KEYS_URL)
        act = _sync(Activation.objects.select_related('provider').filter(
            provider=provider, app=app, owner_sub=user.sub).first())
        if act is not None and act.state == Activation.READY \
                and act.definition_sha256 == definition.sha256 and not act.job_op:
            return Response({'app': app, 'state': 'ready'}, status=200)
        if _user_has_pending_job(user.sub):
            return _err(409, 'busy')
        _refresh_billing(cred, provider)
        if _over_budget(cred, provider):
            return _budget_error(cred, provider)
        payload = {'op': 'build', 'token': _token(cred, provider), 'environment': _environment(app),
                   'definition': _runner_definition(definition)}
        if act is not None and act.key_id:
            payload['key_id'] = act.key_id
        try:
            job = runner.submit(provider.runner, payload)
        except runner.RunnerError as exc:
            return _err(429 if exc.code == 'queue_full' else 503, exc.code)
        if act is None:
            act = Activation(provider=provider, app=app, owner_sub=user.sub)
        act.owner_uid, act.owner_email = user.uid, user.email
        act.state, act.error_code = Activation.BUILDING, None
        act.environment, act.definition_sha256 = _environment(app), definition.sha256
        act.job_id, act.job_op = job, 'build'
        try:
            act.save()
        except IntegrityError:  # double clic concurrent : l'autre requête a gagné
            return _err(409, 'busy')
        return Response({'app': app, 'state': 'building', 'job_id': job}, status=202)

    def delete(self, request, app: str):
        definition = _app_or_404(app)
        act = None
        if definition is not None:
            act = _sync(Activation.objects.select_related('provider').filter(
                provider=definition.provider, app=app, owner_sub=request.user.sub).first())
        if act is None:
            return Response(status=204)
        if act.job_op:
            return _err(409, 'busy')
        provider = act.provider
        cred = UserCredential.objects.filter(provider=provider, owner_sub=request.user.sub).first()
        if cred is None:
            # Sans jeton de compte, rien ne peut être arrêté chez le fournisseur ; le consentement
            # est retiré ici (plus aucune clé remise), l'app Modal s'éteint d'elle-même (0 conteneur).
            act.delete()
            _log('destroy', provider.pk, app=app, uid=request.user.uid, azp=request.user.client_id,
                 ok=False, code='not_configured')
            return Response(status=204)
        payload = {'op': 'destroy', 'token': _token(cred, provider), 'environment': act.environment,
                   'definition': _runner_definition(definition)}
        if act.key_id:
            payload['key_id'] = act.key_id
        try:
            job = runner.submit(provider.runner, payload)
        except runner.RunnerError as exc:
            return _err(429 if exc.code == 'queue_full' else 503, exc.code)
        # La clé est effacée tout de suite : plus aucune remise pendant l'arrêt.
        act.key_secret, act.state, act.error_code = '', Activation.STOPPING, None
        act.job_id, act.job_op = job, 'destroy'
        act.save()
        return Response({'app': app, 'state': 'stopping', 'job_id': job}, status=202)


class RotateView(APIView):
    """POST /api/ai/<app>/rotate — nouvelle clé d'accès, l'ancienne supprimée chez le fournisseur.

    Accepté depuis l'interface d'oauth-hub, ou depuis le frontend de CETTE app pour l'utilisateur
    lui-même (I1.3 v6 : lab-admin fait tourner la clé de `lab-workspace` quand sa remise à
    l'espace échoue). Jamais par un compte de service.
    """

    permission_classes = [IsAuthenticated]

    def post(self, request, app: str):
        user = request.user
        if getattr(user, 'is_service_account', False) or not (
                (user.is_trusted_client and user.client_id == settings.KEYCLOAK_CLIENT_ID)
                or app in user.ai_frontend_apps):
            return _err(403, 'forbidden')
        definition = _app_or_404(app)
        if definition is None:
            return _err(404, 'not_found')
        provider = definition.provider
        act = _sync(Activation.objects.select_related('provider').filter(
            provider=provider, app=app, owner_sub=user.sub).first())
        if act is None or act.state not in (Activation.READY, Activation.OUTDATED) or not act.key_id:
            return _err(409, 'not_ready', state=_not_ready_state(act), manage_url=AI_URL)
        cred = UserCredential.objects.filter(provider=provider, owner_sub=user.sub).first()
        if cred is None:
            return _err(409, 'not_configured', manage_url=KEYS_URL)
        if _user_has_pending_job(user.sub):
            return _err(409, 'busy')
        try:
            job = runner.submit(provider.runner, {
                'op': 'rotate', 'token': _token(cred, provider),
                'environment': act.environment, 'key_id': act.key_id})
            data = runner.wait(provider.runner, job, ROTATE_WAIT_S)
        except runner.RunnerError as exc:
            _log('rotate', provider.pk, app=app, uid=user.uid, azp=user.client_id, ok=False, code=exc.code)
            return _err(429 if exc.code == 'queue_full' else 503, exc.code)
        result = (data or {}).get('result') or {}
        key_id, key_secret = result.get('key_id'), result.get('key_secret')
        if data is not None:
            runner.forget(provider.runner, job)
        if data is None or data['state'] != 'succeeded' or not isinstance(key_id, str) \
                or not key_id or not isinstance(key_secret, str) or not key_secret:
            code = (data or {}).get('error_code') or 'runner_unavailable'
            _log('rotate', provider.pk, app=app, uid=user.uid, azp=user.client_id, ok=False, code=code)
            return _err(503, 'modal_unavailable' if data is not None else 'runner_unavailable')
        act.key_id, act.key_secret = key_id, key_secret
        act.save()
        _log('rotate', provider.pk, app=app, uid=user.uid, azp=user.client_id, ok=True)
        return _no_store(Response({'app': app, 'key_id': key_id}))


class JobView(APIView):
    """GET /api/ai/<app>/job — avancement du dernier job de mon activation (sans sortie brute)."""

    def get(self, request, app: str):
        definition = _app_or_404(app)
        act = None
        if definition is not None:
            act = Activation.objects.select_related('provider').filter(
                provider=definition.provider, app=app, owner_sub=request.user.sub).first()
        if act is None or not act.job_id:
            return _err(404, 'not_found')
        if act.job_op:
            try:
                data = runner.status(act.provider.runner, act.job_id)
            except runner.RunnerError:
                data = {'state': 'running', 'step': None}
            if data is not None and data['state'] in runner.PENDING:
                return Response({'job_id': act.job_id, 'state': data['state'],
                                 'step': data.get('step'), 'error_code': None})
            job_id = act.job_id
            act = _sync(act)
            if act is None:  # arrêt terminé : l'activation n'existe plus
                return Response({'job_id': job_id, 'state': 'succeeded', 'step': None,
                                 'error_code': None})
        failed = act.state == Activation.ERROR
        return Response({'job_id': act.job_id, 'state': 'failed' if failed else 'succeeded',
                         'step': None, 'error_code': act.error_code if failed else None})


RUNTIME_STATES = ('stopped', 'pending', 'starting', 'ready', 'running', 'crashed', 'unknown')
RUNTIME_PHASES = ('boot', 'download', 'load')
RUNTIME_ERRORS = ('gpu_memory', 'model_files', 'startup_timeout', 'engine_failed')


def _runtime_services(result, definition: dict) -> dict | None:
    """Les états de l'exécuteur, réduits aux services déclarés et aux codes connus."""
    services = result.get('services') if isinstance(result, dict) else None
    if not isinstance(services, dict):
        return None
    out = {}
    for name in (s['name'] for s in definition['services']):
        raw = services.get(name) if isinstance(services.get(name), dict) else {}
        since = raw.get('since')
        out[name] = {
            'state': raw.get('state') if raw.get('state') in RUNTIME_STATES else 'unknown',
            'phase': raw.get('phase') if raw.get('phase') in RUNTIME_PHASES else None,
            'since': since if isinstance(since, str) and len(since) <= 40 else None,
            'error': raw.get('error') if raw.get('error') in RUNTIME_ERRORS else None,
        }
    return out


class RuntimeView(APIView):
    """GET /api/ai/<app>/runtime — où en est mon modèle chez le fournisseur ?

    N'attend jamais : rend le dernier relevé, et en lance un nouveau s'il a plus de
    `RUNTIME_MAX_AGE_S` (`refreshing: true` ⇒ rappeler dans quelques secondes). Lecture seule :
    aucun conteneur n'est réveillé, donc aucun coût. Mêmes appelants que `rotate`.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request, app: str):
        user = request.user
        if getattr(user, 'is_service_account', False) or not (
                (user.is_trusted_client and user.client_id == settings.KEYCLOAK_CLIENT_ID)
                or app in user.ai_frontend_apps):
            return _err(403, 'forbidden')
        definition = _app_or_404(app)
        if definition is None:
            return _err(404, 'not_found')
        choice = _choice(definition, user.sub)
        if choice is not None:
            return self._relayed(app, user.sub, definition, choice.provider)
        provider = definition.provider
        act = _sync(Activation.objects.select_related('provider').filter(
            provider=provider, app=app, owner_sub=user.sub).first())
        if act is None or act.state not in (Activation.READY, Activation.OUTDATED) or act.job_op:
            return _err(409, 'not_ready', state=_not_ready_state(act), manage_url=AI_URL)
        cred = UserCredential.objects.filter(provider=provider, owner_sub=user.sub).first()
        if cred is None:
            return _err(409, 'not_configured', manage_url=KEYS_URL)
        self._refresh(act, cred, definition)
        return _no_store(Response({
            'app': app, 'provider': provider.pk, 'services': act.runtime, 'error_code': act.runtime_error or None,
            'checked_at': act.runtime_at.isoformat() if act.runtime_at else None,
            'refreshing': bool(act.runtime_job_id),
        }))

    @staticmethod
    def _relayed(app: str, sub: str, definition: AppDefinition, provider: Provider) -> Response:
        """Fournisseur relayé : rien à démarrer, il est prêt dès que la clé du compte est posée."""
        cred = UserCredential.objects.filter(provider=provider, owner_sub=sub).first()
        if cred is None or cred.refused:
            return _err(409, 'not_ready', state='error' if cred else None, manage_url=AI_URL)
        ready = {'state': 'ready', 'phase': None, 'since': None, 'error': None}
        return _no_store(Response({
            'app': app, 'provider': provider.pk,
            'services': {s['name']: ready for s in definition.definition['services']},
            'error_code': None, 'checked_at': timezone.now().isoformat(), 'refreshing': False,
        }))

    @staticmethod
    def _store(act: Activation, **values) -> None:
        for name, value in values.items():
            setattr(act, name, value)
        Activation.objects.filter(pk=act.pk).update(**values)

    def _refresh(self, act: Activation, cred: UserCredential, definition: AppDefinition) -> None:
        name = act.provider.runner
        try:
            if act.runtime_job_id:
                data = runner.status(name, act.runtime_job_id)
                if data is not None and data['state'] in runner.PENDING:
                    return
                ok = data is not None and data['state'] == 'succeeded'
                services = _runtime_services(data.get('result'), definition.definition) if ok else None
                error = '' if services is not None else (
                    (data or {}).get('error_code') or 'runner_unavailable')
                if data is not None:
                    runner.forget(name, act.runtime_job_id)
                self._store(act, runtime=services, runtime_error=error, runtime_at=timezone.now(),
                            runtime_job_id='')
                return
            if act.runtime_at and timezone.now() - act.runtime_at < timedelta(seconds=RUNTIME_MAX_AGE_S):
                return
            job = runner.submit(name, {'op': 'runtime', 'token': _token(cred, act.provider),
                                       'environment': act.environment,
                                       'definition': _runner_definition(definition)})
            self._store(act, runtime_job_id=job)
        except runner.RunnerError as exc:
            self._store(act, runtime=None, runtime_error=exc.code, runtime_at=timezone.now())


# ══════════════════════════════════════════════════════════════════════════════
# I1.4 — définition d'une app, par son compte de service
# ══════════════════════════════════════════════════════════════════════════════

class AppDefinitionView(APIView):
    """PUT /api/ai/apps/<app>/ — le contenu de `lab-ai.json`, par le compte de service de l'app."""

    permission_classes = [IsAuthenticated]

    def put(self, request, app: str):
        user = request.user
        if not getattr(user, 'is_service_account', False) or user.app != app:
            return _err(403, 'forbidden')
        slugs = set(_static_providers().exclude(runner='').values_list('pk', flat=True))
        try:
            definition = catalogue.validate(request.data, slugs, _models_for,
                                            {p.pk for p in _static_providers() if p.is_relay})
        except catalogue.InvalidDefinition as exc:
            return Response({'detail': exc.detail, 'code': 'invalid', 'field': exc.field}, status=400)
        sha = catalogue.sha256(definition)
        provider = Provider.objects.get(pk=definition['provider'])
        frontend = settings.OAUTH_HUB_AI_APPS[user.client_id]['frontend_client']
        with transaction.atomic():
            existing = AppDefinition.objects.select_for_update().filter(app=app, provider=provider).first()
            changed = existing is None or existing.sha256 != sha
            obj = existing or AppDefinition(app=app, provider=provider)
            obj.service_client, obj.frontend_client = user.client_id, frontend
            obj.definition, obj.sha256 = definition, sha
            obj.save()
            if existing is not None and changed:
                # Elles continuent de servir ; l'utilisateur redéploie depuis « Mes IA ».
                Activation.objects.filter(app=app, provider=provider, state=Activation.READY) \
                    .update(state=Activation.OUTDATED)
        logger.info("Définition d'IA de '%s' enregistrée (changed=%s).", app, changed)
        return Response({'app': app, 'sha256': sha, 'changed': changed})


# ══════════════════════════════════════════════════════════════════════════════
# I1.5 — remise de la clé
# ══════════════════════════════════════════════════════════════════════════════

class KeyView(APIView):
    """POST /api/ai/<app>/key — la clé d'accès de l'app, pour l'utilisateur ou en son nom.

    Seul endroit qui rend un `key_secret`. Aucune mise en cache : droits, activation et budget
    sont relus à chaque appel ; désactiver l'IA ou faire tourner la clé vaut dès l'appel suivant.
    """

    permission_classes = [IsAuthenticated]

    def post(self, request, app: str):
        user = request.user
        body = request.data if isinstance(request.data, dict) else {}
        if getattr(user, 'is_service_account', False):
            if user.app != app:
                return _err(403, 'forbidden')
            sub = body.get('on_behalf_of')
            if not isinstance(sub, str) or not sub or len(sub) > 255:
                return _err(400, 'invalid', field='on_behalf_of')
        else:
            if app not in user.ai_frontend_apps or 'on_behalf_of' in body:
                return _err(403, 'forbidden')
            sub = user.sub
        definition = _app_or_404(app)
        provider = definition.provider if definition else None
        choice = _choice(definition, sub) if definition else None
        if choice is not None:
            return self._relayed(user, app, sub, definition, choice.provider)
        act = None
        if provider is not None and sub:
            act = _sync(Activation.objects.select_related('provider').filter(
                provider=provider, app=app, owner_sub=sub).first())
        if act is None or act.state not in (Activation.READY, Activation.OUTDATED) or act.job_op \
                or not act.key_id or not act.key_secret_encrypted:
            if provider is not None:
                _log('key', provider.pk, app=app, uid=act.owner_uid if act else '',
                     azp=user.client_id, ok=False, code='not_ready')
            return _err(409, 'not_ready', state=_not_ready_state(act), manage_url=AI_URL)
        cred = UserCredential.objects.filter(provider=provider, owner_sub=sub).first()
        _refresh_billing(cred, provider)
        if _over_budget(cred, provider):
            _log('key', provider.pk, app=app, uid=act.owner_uid, azp=user.client_id,
                 ok=False, code='budget_reached')
            return _budget_error(cred, provider)
        _log('key', provider.pk, app=app, uid=act.owner_uid, azp=user.client_id, ok=True)
        return _no_store(Response({
            'app': app, 'auth_scheme': provider.auth_scheme,
            'key_id': act.key_id, 'key_secret': act.key_secret,
            'endpoints': dict(act.endpoints or {}),
        }))

    @staticmethod
    def _relayed(user, app: str, sub: str, definition: AppDefinition, provider: Provider) -> Response:
        """Même forme qu'une clé d'environnement, mais l'adresse est celle du relais d'oauth-hub
        et le secret un ticket court : la clé du compte de l'utilisateur ne sort pas."""
        cred = UserCredential.objects.filter(provider=provider, owner_sub=sub).first()
        ok = cred is not None and not cred.refused
        _log('key', provider.pk, app=app, uid=cred.owner_uid if cred else '', azp=user.client_id,
             ok=ok, code='' if ok else 'not_ready')
        if not ok:
            return _err(409, 'not_ready', state='error' if cred else None, manage_url=AI_URL)
        base = f"{settings.OAUTH_HUB_INTERNAL_URL.rstrip('/')}/api/ai/{app}/relay"
        return _no_store(Response({
            'app': app, 'auth_scheme': provider.auth_scheme,
            'key_id': relay.KEY_ID, 'key_secret': relay.ticket(app, sub, provider.pk),
            'endpoints': {s['name']: base for s in definition.definition['services']},
        }))
