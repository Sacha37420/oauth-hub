"""Permissions — la frontière entre « utiliser » et « administrer » le coffre.

Deux populations, à ne pas confondre :

  Tout membre du lab   connecte SES propres comptes externes et lit SES propres
                       jetons. C'est l'usage courant.
  Les devs             déposent et modifient les identifiants OAuth d'un site
                       (client_id/client_secret), qui sont partagés par tout le
                       lab. Une erreur ici casse la connexion de tout le monde,
                       et le secret déposé engage le lab entier auprès du site.
"""
from django.conf import settings
from rest_framework.permissions import BasePermission, SAFE_METHODS


class IsVaultAdmin(BasePermission):
    """Réservé aux membres d'un groupe de OAUTH_HUB_ADMIN_GROUPS ('developers')."""

    message = (
        "Seuls les membres du groupe des développeurs peuvent modifier les "
        "identifiants OAuth d'un site."
    )

    def has_permission(self, request, view) -> bool:
        return bool(getattr(request.user, 'is_vault_admin', False))


class IsLabAdmin(BasePermission):
    """Réservé à OAUTH_HUB_LAB_ADMIN_GROUPS ('admins') : ce qui engage l'adresse d'envoi du lab."""

    message = "Réservé aux administrateurs du lab."

    def has_permission(self, request, view) -> bool:
        return bool(getattr(request.user, 'is_lab_admin', False))


class IsVaultAdminOrReadOnly(BasePermission):
    """Lecture pour tout membre du lab **authentifié**, écriture pour les devs.

    La lecture est ouverte au-delà des devs parce que la représentation d'un
    Provider est délibérément **sans secret** (cf. ProviderSerializer) : slug,
    nom, portées et état de configuration. Un utilisateur doit pouvoir voir
    quels sites sont connectables sans être dev.

    ⚠ « Ouverte » s'arrête aux comptes authentifiés. Cette classe est déclarée
    en second dans `permission_classes`, DERRIÈRE `IsAuthenticated` : seule,
    elle rendrait la liste des sites lisible **anonymement** (slugs, client_id,
    URI de rappel, et les e-mails de `updated_by`), puisqu'elle répond True à
    toute méthode sûre sans jamais regarder l'identité. Ne pas l'utiliser seule.
    """

    message = IsVaultAdmin.message

    def has_permission(self, request, view) -> bool:
        if request.method in SAFE_METHODS:
            return True
        return bool(getattr(request.user, 'is_vault_admin', False))


class WritableFromHubOnly(BasePermission):
    """Écriture réservée aux requêtes venant de l'interface d'oauth-hub.

    Posée sur la liste blanche `azp` (TrustedClientViewSet) et sur les sites
    (ProviderViewSet), en plus du contrôle de groupe. Sans elle, **toute app déjà autorisée** pourrait, avec le jeton
    d'un dev qui l'utilise, s'ajouter des complices dans la liste : elle détient
    déjà les jetons amont de CE dev, mais y gagnerait ceux de tout le lab, sans
    que personne ait rien décidé. Un jeton obtenu pour « analyser mes dépôts »
    ne doit pas pouvoir servir à élargir la confiance du courtier.

    Le dev garde exactement le même pouvoir, il l'exerce depuis la page prévue
    pour ça — où l'écran lui dit ce qu'il accorde. La lecture reste ouverte : la
    liste ne contient que des `client_id`, valeurs déjà publiques.
    """

    message = (
        "Le coffre (sites et apps autorisées) ne se modifie que depuis l'interface "
        "d'oauth-hub, jamais via une autre application du lab."
    )

    def has_permission(self, request, view) -> bool:
        if request.method in SAFE_METHODS:
            return True
        return getattr(request.user, 'client_id', '') == settings.KEYCLOAK_CLIENT_ID


class LabUserOnly(BasePermission):
    """Un utilisateur arrivé par un client de la liste `TrustedClient`.

    Posée par défaut sur toute vue (REST_FRAMEWORK), et explicitement sur les
    vues qui redéfinissent `permission_classes`. Elle refuse les deux identités
    élargies par le chantier modal-ia (I1.2), qui n'ouvrent chacune que les
    routes d'IA qui les déclarent :
      • le compte de service d'une app (`OAUTH_HUB_AI_APPS`) ;
      • un utilisateur dont le jeton vient du frontend d'une app à IA qui n'est
        pas, par ailleurs, dans « Apps autorisées ».
    """

    message = "Ce client n'a accès qu'à la clé d'IA de son application."

    def has_permission(self, request, view) -> bool:
        user = request.user
        return bool(
            user and getattr(user, 'is_authenticated', False)
            and not getattr(user, 'is_service_account', False)
            and getattr(user, 'is_trusted_client', False)
        )
