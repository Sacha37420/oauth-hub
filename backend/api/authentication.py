"""Authentification Keycloak — Verrou 2 (serrure de l'API) pour oauth-hub.

Deux écarts assumés par rapport au template, tous deux dictés par le rôle de
cette app :

1. **`azp` contre une liste blanche** et non contre un client unique. Toute la
   raison d'être d'oauth-hub est d'être appelée par d'AUTRES apps au nom de
   leurs utilisateurs : leur frontend obtient un jeton dont `azp` est leur
   propre client_id, jamais `oauth-hub`. Même mécanisme que `storage`
   (KEYCLOAK_TRUSTED_CLIENTS, cf. CLAUDE.md) — et même propriété de sécurité
   préservée : `admin-cli` n'y figure jamais, donc le password grant ouvert par
   défaut sur le realm ne donne accès à rien ici.

   ⚠ Contrairement à `storage`, la liste ne vient **pas** du `.env` : elle vit
   en base (`models.TrustedClient`) et s'édite depuis l'interface, par les mêmes
   devs qui déposent les identifiants des sites. Le raisonnement de sécurité —
   et les trois invariants non éditables qui le tiennent, dont l'impossibilité
   d'autoriser `admin-cli` — est dans la docstring de `TrustedClient`.

2. **« au moins un groupe »** plutôt qu'un groupe nommé. La règle voulue est :
   tout compte réellement rattaché au lab peut connecter ses propres comptes
   externes ; un compte fraîchement auto-inscrit, qui n'a encore aucun groupe,
   n'accède à rien. `create-app-client.sh` reçoit donc la liste complète des
   groupes du realm dans `--require-group`, ce qui donne la même sémantique
   côté navigateur (Verrou 1) sans inventer de mécanisme parallèle.

   ⚠ Conséquence de maintenance : **un nouveau groupe LDAP doit être ajouté à
   `KEYCLOAK_REQUIRED_GROUPS` (et à `.keycloak-client-opts`)**, sinon ses
   membres seront refusés ici alors qu'ils sont bien rattachés au lab.
"""
import jwt
from jwt import PyJWKClient, PyJWKClientError, InvalidTokenError
from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed
from django.conf import settings

from .models import MailApp, TrustedClient


class KeycloakUser:
    """Identité construite depuis les claims du JWT Keycloak."""

    is_authenticated = True
    is_active = True

    def __init__(self, claims: dict) -> None:
        self.email: str = claims.get('email', '')
        self.username: str = claims.get('preferred_username', self.email)
        self.groups: list[str] = list(claims.get('groups') or [])
        self.claims = claims
        # `azp` est conservé : les vues en ont besoin pour tracer QUELLE app a
        # demandé un jeton amont (cf. TokenView), information qui disparaîtrait
        # si on ne gardait que l'identité humaine.
        self.client_id: str = claims.get('azp', '')
        # `sub` : identité immuable, à laquelle sont rattachées les clés fixes et
        # les activations d'IA (un email peut changer dans l'annuaire).
        self.sub: str = claims.get('sub', '')
        self.uid: str = claims.get('preferred_username', '')
        self.pk = self.email
        # Client accepté par la liste `TrustedClient` (accès complet d'un
        # utilisateur) ou seulement comme frontend d'une app à IA (OAUTH_HUB_AI_APPS),
        # qui n'ouvre que la remise de SA clé pour CETTE app (I1.2).
        self.is_trusted_client: bool = True
        self.ai_frontend_apps: frozenset[str] = frozenset()
        self.is_service_account = False

    def __str__(self) -> str:
        return self.username

    @property
    def is_vault_admin(self) -> bool:
        """Droit de déposer/modifier les identifiants d'un site.

        Distinct de « peut utiliser l'app » : tout membre du lab connecte ses
        propres comptes, seuls les devs touchent aux identifiants partagés.
        """
        admin_groups = {
            g.strip() for g in settings.OAUTH_HUB_ADMIN_GROUPS.split(',') if g.strip()
        }
        return bool(admin_groups & set(self.groups))

    @property
    def is_lab_admin(self) -> bool:
        """Administrateur du LAB (`admins`), pas seulement du coffre : compte d'envoi de repli."""
        return bool(settings.OAUTH_HUB_LAB_ADMIN_GROUPS & set(self.groups))


def _is_client_credentials(claims: dict) -> bool:
    """Jeton obtenu par le client lui-même, et non par une personne passée par ce client."""
    return claims.get('preferred_username') == f"service-account-{str(claims.get('azp')).lower()}"


class KeycloakServiceUser:
    """Compte de service d'une app à IA (`<app>-admin`, client_credentials).

    Même mécanisme que `storage` (KEYCLOAK_SERVICE_WRITE_SHARES) : pas d'humain
    derrière, donc ni email ni groupes à exiger. Ce que ce compte peut faire est
    borné ailleurs, en un seul endroit par route : enregistrer la définition de
    SON app (I1.4) et obtenir la clé de SON app au nom d'un utilisateur qui l'a
    activée (I1.5). Toute autre route le refuse (`permissions.LabUserOnly`).
    """

    is_authenticated = True
    is_active = True
    is_service_account = True
    is_vault_admin = False
    is_trusted_client = False
    ai_frontend_apps: frozenset[str] = frozenset()
    groups: list[str] = []

    def __init__(self, client_id: str, app: str, claims: dict) -> None:
        self.client_id = client_id
        self.app = app
        self.is_client_credentials = _is_client_credentials(claims)
        self.claims = claims
        self.sub = ''
        self.uid = ''
        self.username = f'service:{client_id}'
        self.email = ''
        self.pk = self.username

    def __str__(self) -> str:
        return self.username


class KeycloakJWTAuthentication(BaseAuthentication):
    """Valide un Bearer JWT Keycloak via le JWKS du realm."""

    _jwks_client: PyJWKClient | None = None

    @classmethod
    def _get_jwks_client(cls) -> PyJWKClient:
        if cls._jwks_client is None:
            jwks_uri = (
                f'{settings.KEYCLOAK_ISSUER_URI}'
                '/protocol/openid-connect/certs'
            )
            cls._jwks_client = PyJWKClient(jwks_uri, cache_keys=True)
        return cls._jwks_client

    @classmethod
    def decode(cls, token: str) -> dict:
        """Signature et expiration seulement : l'appelant contrôle `azp` et le reste."""
        try:
            client = cls._get_jwks_client()
            signing_key = client.get_signing_key_from_jwt(token)
            return jwt.decode(
                token,
                signing_key.key,
                algorithms=['RS256'],
                options={
                    'verify_exp': True,
                    # PyJWT ne vérifie `exp` que s'il est présent : un jeton
                    # sans échéance serait valable pour toujours.
                    'require': ['exp'],
                    # L'audience varie selon le client Keycloak appelant ; c'est
                    # `azp` qui porte le contrôle, cf. docstring du module.
                    'verify_aud': False,
                },
            )
        except InvalidTokenError as exc:
            raise AuthenticationFailed(f'Token invalide : {exc}') from exc
        except PyJWKClientError as exc:
            # Clé `kid` absente du JWKS, ou JWKS injoignable : PyJWKClientError
            # n'hérite pas d'InvalidTokenError. Sans cette branche, un jeton
            # forgé avec un `kid` quelconque provoquait une erreur 500.
            raise AuthenticationFailed('Token invalide : clé de signature introuvable.') from exc

    def authenticate(self, request):
        auth_header = request.headers.get('Authorization', '')
        if not auth_header.startswith('Bearer '):
            # Pas de repli sur ?token= ici, contrairement à `storage` : aucune
            # réponse de cette API n'est destinée à une balise <img> ou à un
            # loader tiers, et un jeton amont GitHub n'a rien à faire dans une
            # URL (journaux d'accès, Referer, historique du navigateur).
            return None
        token = auth_header[7:]

        claims = self.decode(token)

        azp = claims.get('azp')
        # Clients intégrés du realm (`admin-cli` en tête) : refusés AVANT toute
        # autre liste, même si un `.env` les nommait dans OAUTH_HUB_AI_APPS.
        if not azp or azp in TrustedClient.RESERVED_CLIENT_IDS:
            raise AuthenticationFailed(f"Ce token a été émis par un client non autorisé : '{azp}'.")

        # Compte de service d'une app à IA (I1.2) : pas d'email ni de groupes.
        service = settings.OAUTH_HUB_AI_APPS.get(azp)
        if service is not None and azp != settings.KEYCLOAK_CLIENT_ID:
            return KeycloakServiceUser(azp, service['app'], claims), token

        # Compte de service d'une app qui envoie des emails sans avoir d'IA : `app` vide, donc
        # aucune route d'IA ne le reconnaît ; seule `POST /api/mail/send` l'accepte.
        if _is_client_credentials(claims) and MailApp.objects.filter(service_client=azp, enabled=True).exists():
            return KeycloakServiceUser(azp, '', claims), token

        trusted = TrustedClient.is_trusted(azp)
        ai_frontend_apps = frozenset(
            entry['app'] for entry in settings.OAUTH_HUB_AI_APPS.values()
            if entry['frontend_client'] == azp
        )
        if not trusted and not ai_frontend_apps:
            raise AuthenticationFailed(
                f"Ce token a été émis par un client non autorisé : '{azp}'. "
                "Un développeur doit ajouter ce client_id dans la page « Apps "
                "autorisées » d'oauth-hub pour lui permettre de demander des "
                "jetons amont."
            )

        # Cloisonnement : au moins un groupe en commun. La liste vient de
        # KEYCLOAK_REQUIRED_GROUPS, renseignée par create-app-client.sh à partir
        # de --require-group. Vide ⇒ aucun filtre, ce qui serait une régression
        # de sécurité pour CETTE app : on le refuse explicitement plutôt que de
        # laisser passer tout le realm en silence.
        required = {
            g.strip() for g in settings.KEYCLOAK_REQUIRED_GROUPS.split(',') if g.strip()
        }
        if not required:
            raise AuthenticationFailed(
                "KEYCLOAK_REQUIRED_GROUPS est vide dans oauth-hub/.env : cette "
                "app distribuerait des jetons à tout compte du realm, y compris "
                "un compte auto-inscrit sans aucun groupe. Relancez "
                "create-app-client.sh avec --require-group."
            )

        groups = set(claims.get('groups') or [])
        if not (required & groups):
            raise AuthenticationFailed(
                "Accès réservé aux comptes rattachés à au moins un groupe du "
                "lab. Demandez à un administrateur de vous ajouter à un groupe."
            )

        if not claims.get('email'):
            raise AuthenticationFailed(
                "Le token ne contient pas de claim 'email'. Sans identité "
                "stable, impossible de rattacher un jeton amont à une personne."
            )

        if not claims.get('sub'):
            # Clés de compte et activations d'IA sont rattachées au `sub` : sans
            # lui, tous les jetons concernés partageraient la même ligne (`''`).
            raise AuthenticationFailed(
                "Le token ne contient pas de claim 'sub' (portée « basic » du "
                "client Keycloak) : identité immuable introuvable."
            )

        user = KeycloakUser(claims)
        user.is_trusted_client = trusted
        user.ai_frontend_apps = ai_frontend_apps
        return user, token
