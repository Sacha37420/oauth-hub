"""Envoi d'emails : chacun son compte SMTP, un compte de repli, et une route d'envoi pour les apps.

  Utilisateur   pose SON compte d'envoi (`/api/smtp/`).
  `admins`      posent le compte de repli et la liste des apps qui peuvent envoyer.
  Une app       demande un envoi avec SON compte de service (`POST /api/mail/send`) ; elle ne voit
                jamais un mot de passe.

Compte utilisé, dans l'ordre : la personne connectée, le propriétaire de l'app, le repli. On passe
au suivant quand il n'y a PAS de compte, jamais quand un compte existe et échoue : l'email partirait
sinon d'une autre adresse sans que personne ne le sache.

Pourquoi le jeton d'un utilisateur ne suffit pas pour envoyer : le navigateur le détient, donc tout
membre du lab pourrait écrire à n'importe qui avec le compte du propriétaire ou du lab. Il n'est
qu'une PREUVE, jointe par le backend de l'app (`X-Lab-User-Token`), et il empêche ce backend
d'envoyer au nom de quelqu'un qui n'est pas là.
"""
from __future__ import annotations

import logging
from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.permissions import BasePermission, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from . import crypto, smtp
from .authentication import KeycloakJWTAuthentication
from .models import MailApp, MailLog, SmtpAccount, TrustedClient
from .permissions import IsLabAdmin, LabUserOnly, WritableFromHubOnly
from .views_ai import APP_RE

logger = logging.getLogger(__name__)

SMTP_URL = '/oauth-hub/email'
TEST_INTERVAL_S = 30
MAX_REQUEST_BYTES = 8 * 1024 * 1024     # 5 Mo de pièces jointes en base64, et le texte
LOG_KEEP = timedelta(days=90)


def _err(status: int, code: str, detail: str, **extra) -> Response:
    return Response({'detail': detail, 'code': code, **extra}, status=status)


def _invalid(exc: smtp.Invalid) -> Response:
    return _err(400, 'invalid', exc.detail, field=exc.field)


def _public(account: SmtpAccount | None) -> dict | None:
    """Construit champ par champ : le mot de passe n'y est pas."""
    if account is None:
        return None
    return {'host': account.host, 'port': account.port, 'security': account.security,
            'username': account.username, 'from_email': account.from_email,
            'has_password': bool(account.password_encrypted),
            'updated_at': account.updated_at, 'last_ok_at': account.last_ok_at,
            'last_error': account.last_error, 'last_error_at': account.last_error_at}


def _fallback() -> SmtpAccount | None:
    return SmtpAccount.objects.filter(kind=SmtpAccount.FALLBACK).first()


def _deliver(account: SmtpAccount, message: dict) -> list[str]:
    """Envoie et note l'issue sur le compte, pour que son titulaire la voie."""
    row = SmtpAccount.objects.filter(pk=account.pk)
    try:
        try:
            secret = account.as_dict()
        except ValueError:      # clé de chiffrement changée depuis l'écriture
            raise smtp.SendError('mot de passe enregistré illisible : ressaisissez-le') from None
        refused = smtp.send(secret, message)
    except smtp.SendError as exc:
        row.update(last_error=exc.detail, last_error_at=timezone.now())
        raise
    row.update(last_ok_at=timezone.now(), last_error='', last_error_at=None)
    return refused


# ── Comptes d'envoi ───────────────────────────────────────────────────────────

class _AccountView(APIView):
    """Lecture, écriture et suppression d'UN compte ; les sous-classes disent lequel."""

    def key(self, request) -> dict:
        raise NotImplementedError

    def put(self, request):
        key = self.key(request)
        try:
            with transaction.atomic():
                account = SmtpAccount.objects.select_for_update().filter(**key).first()
                try:
                    current = account.as_dict() if account else None
                except ValueError:
                    current = None      # ancien mot de passe illisible : tout est à ressaisir
                data = smtp.validate(request.data, current)
                account = account or SmtpAccount(**key)
                account.password_encrypted = crypto.encrypt(data.pop('password'))
                for field, value in data.items():
                    setattr(account, field, value)
                if account.kind == SmtpAccount.USER:
                    account.owner_uid = request.user.uid
                account.updated_by = request.user.uid
                account.last_error, account.last_error_at = '', None
                account.save()
        except smtp.Invalid as exc:
            return _invalid(exc)
        except IntegrityError:
            return _err(409, 'busy', 'Enregistrement simultané : réessayez.')
        logger.info('SMTP compte %s enregistré par %s', account.kind, request.user.uid)
        return Response(_public(account))

    def delete(self, request):
        SmtpAccount.objects.filter(**self.key(request)).delete()
        return Response(status=204)


class _TestView(APIView):
    """Envoie un message d'essai, à l'adresse du compte de l'appelant et nulle part ailleurs."""

    def key(self, request) -> dict:
        raise NotImplementedError

    def post(self, request):
        account = SmtpAccount.objects.filter(**self.key(request)).first()
        if account is None:
            return _err(404, 'no_smtp', "Aucun compte d'envoi enregistré.")
        now = timezone.now()
        limit = now - timedelta(seconds=TEST_INTERVAL_S)
        # Réservation atomique : deux clics simultanés ne font qu'un envoi.
        rows = SmtpAccount.objects.filter(pk=account.pk)
        if not (rows.filter(last_test_at=None) | rows.filter(last_test_at__lt=limit)).update(last_test_at=now):
            return _err(429, 'rate_limited', f'Un essai toutes les {TEST_INTERVAL_S} secondes.')
        try:
            to = smtp.address(request.user.email, 'email')
            _deliver(account, {
                'to': [to], 'subject': "Essai d'envoi — lab", 'from_name': '', 'html': '',
                'text': "Ceci est un email d'essai demandé depuis oauth-hub.\n"
                        "Si vous le lisez, ce compte d'envoi fonctionne.\n"})
        except smtp.Invalid as exc:
            return _invalid(exc)
        except smtp.SendError as exc:
            return _err(502, 'smtp_error', f'Email non envoyé : {exc.detail}.')
        return Response({'sent': True, 'to': to})


class MySmtpView(_AccountView):
    """GET/PUT/DELETE /api/smtp/ — mon compte d'envoi, et si le lab a un repli."""

    permission_classes = [IsAuthenticated, LabUserOnly, WritableFromHubOnly]

    def key(self, request) -> dict:
        return {'kind': SmtpAccount.USER, 'owner_sub': request.user.sub}

    def get(self, request):
        admin = request.user.is_lab_admin
        fallback = _fallback()
        return Response({
            'mine': _public(SmtpAccount.objects.filter(**self.key(request)).first()),
            'has_fallback': fallback is not None,
            'is_lab_admin': admin,
            **({'fallback': _public(fallback)} if admin else {}),
        })


class MySmtpTestView(_TestView):
    permission_classes = [IsAuthenticated, LabUserOnly, WritableFromHubOnly]
    key = MySmtpView.key


class FallbackSmtpView(_AccountView):
    """PUT/DELETE /api/smtp/fallback/ — le compte de repli du lab (`admins`)."""

    permission_classes = [IsAuthenticated, LabUserOnly, IsLabAdmin, WritableFromHubOnly]

    def key(self, request) -> dict:
        return {'kind': SmtpAccount.FALLBACK, 'owner_sub': ''}


class FallbackSmtpTestView(_TestView):
    permission_classes = [IsAuthenticated, LabUserOnly, IsLabAdmin, WritableFromHubOnly]
    key = FallbackSmtpView.key


# ── Apps autorisées à envoyer ─────────────────────────────────────────────────

def _mail_app(row: MailApp) -> dict:
    return {'app': row.app, 'service_client': row.service_client, 'frontend_client': row.frontend_client,
            'owner_uid': row.owner_uid, 'enabled': row.enabled,
            'updated_at': row.updated_at, 'updated_by': row.updated_by}


class MailAppListView(APIView):
    """GET /api/smtp/apps/ — qui peut envoyer (`admins`)."""

    permission_classes = [IsAuthenticated, LabUserOnly, IsLabAdmin]

    def get(self, request):
        return Response([_mail_app(row) for row in MailApp.objects.all()])


class MailAppView(APIView):
    """PUT/DELETE /api/smtp/apps/<app>/ (`admins`, depuis l'interface d'oauth-hub)."""

    permission_classes = [IsAuthenticated, LabUserOnly, IsLabAdmin, WritableFromHubOnly]

    def put(self, request, app: str):
        data = request.data
        try:
            if not APP_RE.fullmatch(app):
                raise smtp.Invalid('app', "app : nom d'application du lab attendu.")
            if not isinstance(data, dict) or set(data) - {'service_client', 'frontend_client', 'owner_uid', 'enabled'}:
                raise smtp.Invalid('', 'Corps invalide.')
            service = smtp.line(data.get('service_client') or f'{app}-admin', 'service_client', 255).strip()
            frontend = smtp.line(data.get('frontend_client') or app, 'frontend_client', 255).strip()
            owner = smtp.line(data.get('owner_uid'), 'owner_uid', 255).strip()
            enabled = data.get('enabled', True)
            if not isinstance(enabled, bool):
                raise smtp.Invalid('enabled', 'enabled : vrai ou faux.')
            for field, client in (('service_client', service), ('frontend_client', frontend)):
                if client in TrustedClient.RESERVED_CLIENT_IDS:
                    raise smtp.Invalid(field, f'{field} : client intégré de Keycloak, jamais autorisable.')
            if service in (frontend, settings.KEYCLOAK_CLIENT_ID):
                raise smtp.Invalid('service_client', 'service_client : compte de service attendu (ex. mon-app-admin).')
        except smtp.Invalid as exc:
            return _invalid(exc)
        try:
            with transaction.atomic():
                row, _ = MailApp.objects.update_or_create(app=app, defaults={
                    'service_client': service, 'frontend_client': frontend, 'owner_uid': owner,
                    'enabled': enabled, 'updated_by': request.user.uid})
        except IntegrityError:
            return _err(400, 'invalid', 'service_client : déjà utilisé par une autre application.',
                        field='service_client')
        logger.info('SMTP app %s (propriétaire %s, active %s) par %s', app, owner, enabled, request.user.uid)
        return Response(_mail_app(row))

    def delete(self, request, app: str):
        MailApp.objects.filter(app=app).delete()
        return Response(status=204)


# ── Envoi pour une app ────────────────────────────────────────────────────────

class IsMailService(BasePermission):
    """Le compte de service d'une app autorisée à envoyer — jamais le jeton d'une personne."""

    message = "Seul le compte de service d'une application autorisée peut envoyer un email."

    def has_permission(self, request, view) -> bool:
        user = request.user
        if not getattr(user, 'is_service_account', False) or not user.is_client_credentials:
            return False
        view.mail_app = MailApp.objects.filter(service_client=user.client_id, enabled=True).first()
        return view.mail_app is not None


def _account_for(row: MailApp, user_sub: str) -> tuple[str, SmtpAccount | None]:
    users = SmtpAccount.objects.filter(kind=SmtpAccount.USER)
    if user_sub:
        mine = users.filter(owner_sub=user_sub).first()
        if mine:
            return 'user', mine
    # Un uid réattribué à un nouveau compte laisse l'ancienne ligne : la plus récente l'emporte.
    owner = users.filter(owner_uid=row.owner_uid).order_by('-updated_at').first()
    return ('owner', owner) if owner else ('fallback', _fallback())


class MailSendView(APIView):
    """POST /api/mail/send — envoie un email pour une app. Voir README, « Envoi d'emails »."""

    permission_classes = [IsAuthenticated, IsMailService]

    def post(self, request):
        row = self.mail_app
        try:
            if int(request.META.get('CONTENT_LENGTH') or 0) > MAX_REQUEST_BYTES:
                return _err(413, 'too_large', 'Message trop volumineux.')
        except ValueError:
            return _err(400, 'invalid', 'Requête invalide.', field='')
        user_sub = ''
        proof = request.headers.get('X-Lab-User-Token', '')
        if proof:
            try:
                claims = KeycloakJWTAuthentication.decode(proof)
            except AuthenticationFailed:
                claims = {}
            user_sub = claims.get('sub') or ''
            if not user_sub or claims.get('azp') != row.frontend_client:
                # Pas de passage silencieux au compte suivant : l'app croit envoyer pour quelqu'un.
                return _err(403, 'user_token_invalid',
                            "Jeton de l'utilisateur invalide, expiré, ou émis pour une autre application.")
        try:
            message = smtp.read_message(request.data)
        except smtp.Invalid as exc:
            return _invalid(exc)

        now = timezone.now()
        if MailLog.objects.filter(app=row.app, at__gte=now - timedelta(hours=1)).count() \
                >= settings.OAUTH_HUB_MAIL_MAX_PER_HOUR:
            return _err(429, 'rate_limited', "Trop d'emails envoyés par cette application depuis une heure.")
        MailLog.objects.filter(at__lt=now - LOG_KEEP).delete()

        source, account = _account_for(row, user_sub)
        if account is None:
            return _err(409, 'no_smtp', "Aucun compte d'envoi : ajoutez le vôtre dans oauth-hub, « Mon email ».",
                        manage_url=SMTP_URL)
        # Noté avant l'envoi, qui peut durer : la limite horaire compte aussi les envois en cours.
        entry = MailLog.objects.create(app=row.app, source=source, account_uid=account.owner_uid,
                                       recipients=len(message['to']), ok=False, code='sending')
        try:
            refused = _deliver(account, message)
        except smtp.SendError as exc:
            MailLog.objects.filter(pk=entry.pk).update(code='smtp_error')
            logger.info('Email app=%s source=%s échec', row.app, source)
            return _err(502, 'smtp_error', f'Email non envoyé : {exc.detail}.', source=source, manage_url=SMTP_URL)
        MailLog.objects.filter(pk=entry.pk).update(ok=True, code='')
        logger.info('Email app=%s source=%s destinataires=%d', row.app, source, len(message['to']))
        return Response({'sent': True, 'source': source, 'refused': refused})
