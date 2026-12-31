"""Modèles du coffre OAuth.

Quatre objets, et une règle de cardinalité qui structure toute l'app :

  Provider              un SITE (github.com, gitlab.com…) — les identifiants
                        OAuth appartiennent au site, JAMAIS à l'app qui veut
                        s'y authentifier. Une seule app OAuth GitHub est
                        enregistrée pour tout le lab ; dix apps consommatrices
                        se partagent le même `client_id`/`client_secret`.
  Connection            le jeton d'UN utilisateur du lab pour UN site.
  PendingAuthorization  l'état éphémère d'un aller-retour vers le site.
  TrustedClient         une app du lab autorisée à réclamer un jeton amont.
"""
from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone

from . import crypto


class Provider(models.Model):
    """Un site OAuth2 et les identifiants que le lab y a enregistrés.

    Volontairement générique (URLs d'autorisation et de jeton en base, pas de
    branche `if slug == 'github'` nulle part) : ajouter GitLab ou Google doit
    être une saisie de formulaire par un dev, pas un déploiement de code.
    """

    slug = models.SlugField(
        primary_key=True, max_length=64,
        help_text="Identifiant court utilisé dans les URLs : 'github', 'gitlab'…",
    )
    display_name = models.CharField(max_length=120)
    # Deux familles de fournisseurs, sans aucune branche sur le slug : le code
    # ne lit que `kind`, `runner` et `auth_scheme` (chantier modal-ia, I1.1).
    #   oauth2       un site OAuth2 (GitHub…) : aller-retour, jeton amont.
    #   static_keys  des clés fixes déposées par chaque utilisateur (Modal…),
    #                exploitées par un exécuteur interne (`runner`).
    KIND_OAUTH2 = 'oauth2'
    KIND_STATIC_KEYS = 'static_keys'
    KIND_CHOICES = [(KIND_OAUTH2, 'OAuth2'), (KIND_STATIC_KEYS, 'Clés fixes par utilisateur')]
    kind = models.CharField(max_length=20, choices=KIND_CHOICES, default=KIND_OAUTH2)
    credential_fields = models.JSONField(
        default=list, blank=True,
        help_text="static_keys : noms des champs que l'utilisateur dépose (ex. token_id, token_secret).",
    )
    auth_scheme = models.CharField(
        max_length=40, blank=True,
        help_text="static_keys : comment une app présente la clé remise (ex. modal-proxy).",
    )
    endpoint_host_suffixes = models.JSONField(
        default=list, blank=True,
        help_text="static_keys : suffixes d'hôte admis pour un point d'accès (ex. .modal.run).",
    )
    runner = models.CharField(
        max_length=40, blank=True,
        help_text="static_keys : nom de l'exécuteur interne (vide = aucun).",
    )
    # Fournisseur à API déjà en service (Mistral, Albert) : rien à construire, oauth-hub
    # relaie lui-même les appels (`views_relay.py`) et la clé de l'utilisateur ne sort pas.
    api_base = models.URLField(
        max_length=200, blank=True,
        help_text="static_keys sans exécuteur : base de l'API compatible OpenAI (…/v1).",
    )
    chat_models = models.JSONField(
        default=list, blank=True,
        help_text="Modèles proposés, le premier par défaut : [{id, label}].",
    )
    # Facultatifs pour un fournisseur static_keys ; exigés pour oauth2 par le
    # sérialiseur (ProviderSerializer.validate).
    authorization_url = models.URLField(
        max_length=500, blank=True,
        help_text="Ex. https://github.com/login/oauth/authorize",
    )
    token_url = models.URLField(
        max_length=500, blank=True,
        help_text="Ex. https://github.com/login/oauth/access_token",
    )
    client_id = models.CharField(max_length=255, blank=True)
    # Chiffré au repos — cf. api/crypto.py. Le nom de colonne dit explicitement
    # « encrypted » pour qu'un coup d'œil au schéma SQL ne laisse aucun doute.
    client_secret_encrypted = models.TextField(blank=True, default='')
    default_scopes = models.CharField(
        max_length=500, blank=True,
        help_text="Portées demandées par défaut, séparées par des espaces.",
    )
    scope_separator = models.CharField(
        max_length=4, default=' ',
        help_text="Séparateur attendu par le site dans le paramètre `scope`.",
    )
    use_pkce = models.BooleanField(
        default=False,
        help_text=(
            "Ajoute PKCE S256 à l'aller-retour avec le site. GitHub ne le "
            "supporte pas pour les OAuth Apps ; GitLab et Google, oui."
        ),
    )
    account_url = models.URLField(
        max_length=500, blank=True,
        help_text=(
            "Optionnel — endpoint renvoyant le profil du compte connecté "
            "(ex. https://api.github.com/user). Sert uniquement à afficher à "
            "l'utilisateur QUEL compte il a relié."
        ),
    )
    account_label_field = models.CharField(
        max_length=64, blank=True, default='login',
        help_text="Champ JSON de la réponse `account_url` à afficher ('login', 'email'…).",
    )
    enabled = models.BooleanField(default=True)
    notes = models.TextField(
        blank=True,
        help_text="Aide-mémoire pour les devs : où l'app est enregistrée, par qui…",
    )
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.EmailField(max_length=255, blank=True)

    class Meta:
        db_table = 'providers'
        ordering = ['slug']

    def __str__(self) -> str:
        return self.display_name or self.slug

    # ── Secret : jamais manipulé en clair par les vues ────────────────────────
    @property
    def client_secret(self) -> str:
        return crypto.decrypt(self.client_secret_encrypted)

    @client_secret.setter
    def client_secret(self, value: str) -> None:
        self.client_secret_encrypted = crypto.encrypt(value or '')

    @property
    def has_client_secret(self) -> bool:
        return bool(self.client_secret_encrypted)

    @property
    def is_configured(self) -> bool:
        """Utilisable pour une vraie connexion.

        Un Provider créé sans secret est légitime — un dev peut déposer l'URL et
        le client_id, puis revenir coller le secret. Il ne doit simplement pas
        apparaître comme connectable aux utilisateurs.
        """
        if self.kind != self.KIND_OAUTH2:
            return False
        return bool(self.client_id and self.has_client_secret and self.enabled)

    @property
    def is_relay(self) -> bool:
        return self.kind == self.KIND_STATIC_KEYS and bool(self.api_base and self.chat_models)

    def scopes_as_param(self, scopes: str = '') -> str:
        """Assemble le paramètre `scope` avec le séparateur attendu par le site."""
        raw = (scopes or self.default_scopes or '').split()
        # Défense en profondeur : une fiche héritée d'un import ou d'une
        # migration pourrait porter un séparateur vide, qui collerait les
        # portées entre elles au lieu de les séparer.
        return (self.scope_separator or ' ').join(raw)


class Connection(models.Model):
    """Le jeton amont d'un utilisateur du lab pour un site.

    Un enregistrement par (site, utilisateur) : le jeton appartient à la
    personne, pas à l'app qui le demande. C'est ce qui permet à `storage_analysis`
    et à une app web du lab de réutiliser la même connexion GitHub sans que
    l'utilisateur ait à la refaire deux fois.
    """

    provider = models.ForeignKey(
        Provider, on_delete=models.CASCADE, related_name='connections',
    )
    user_email = models.EmailField(max_length=255)
    access_token_encrypted = models.TextField()
    refresh_token_encrypted = models.TextField(blank=True, default='')
    token_type = models.CharField(max_length=40, default='bearer')
    scope = models.CharField(max_length=500, blank=True)
    # NULL ⇒ le site n'a pas annoncé d'expiration. C'est le cas d'une OAuth App
    # GitHub, dont le jeton est durable — voir la limite documentée dans le
    # README de l'app (section « Limite connue »).
    expires_at = models.DateTimeField(null=True, blank=True)
    account_label = models.CharField(
        max_length=200, blank=True,
        help_text="Identité côté site (login GitHub…), pour affichage seulement.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'connections'
        ordering = ['provider_id', 'user_email']
        constraints = [
            models.UniqueConstraint(
                fields=['provider', 'user_email'], name='uniq_connection_per_user_provider',
            ),
        ]

    def __str__(self) -> str:
        return f'{self.user_email} → {self.provider_id}'

    @property
    def access_token(self) -> str:
        return crypto.decrypt(self.access_token_encrypted)

    @access_token.setter
    def access_token(self, value: str) -> None:
        self.access_token_encrypted = crypto.encrypt(value or '')

    @property
    def refresh_token(self) -> str:
        return crypto.decrypt(self.refresh_token_encrypted)

    @refresh_token.setter
    def refresh_token(self, value: str) -> None:
        self.refresh_token_encrypted = crypto.encrypt(value or '')

    @property
    def is_expired(self) -> bool:
        """Marge de 60 s : un jeton qui expire pendant le trajet réseau vers le
        site consommateur doit être considéré comme déjà mort ici."""
        if self.expires_at is None:
            return False
        return timezone.now() >= self.expires_at - timedelta(seconds=60)


class PendingAuthorization(models.Model):
    """Le `state` d'un aller-retour en cours, et à qui il appartient.

    **C'est la pièce de sécurité du flux.** Le site renvoie le navigateur sur
    `/api/callback/<slug>/` sans aucun jeton Keycloak — cette requête-là est
    forcément anonyme. Sans état côté serveur, rien ne dirait à qui rattacher
    le jeton obtenu, et n'importe qui pourrait faire déposer son propre jeton
    GitHub dans le compte d'un autre (ou l'inverse : se faire attribuer le
    jeton d'autrui) en rejouant une URL de callback.

    D'où : `state` aléatoire, lié à l'utilisateur authentifié qui a démarré le
    flux, à usage unique (supprimé à la consommation) et à durée de vie courte.
    """

    TTL = timedelta(minutes=10)

    state = models.CharField(primary_key=True, max_length=64)
    provider = models.ForeignKey(Provider, on_delete=models.CASCADE)
    user_email = models.EmailField(max_length=255)
    # L'URI exacte envoyée au site à l'aller : le site la revérifie à l'échange,
    # elle doit donc être rejouée à l'identique et non recalculée.
    redirect_uri = models.URLField(max_length=500)
    code_verifier = models.CharField(max_length=128, blank=True)
    return_url = models.URLField(
        max_length=500, blank=True,
        help_text="Où renvoyer le navigateur une fois la connexion établie.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'pending_authorizations'
        ordering = ['-created_at']

    def __str__(self) -> str:
        return f'{self.user_email} → {self.provider_id} ({self.state[:8]}…)'

    @property
    def is_expired(self) -> bool:
        return timezone.now() >= self.created_at + self.TTL

    @classmethod
    def purge_expired(cls) -> int:
        """Supprime les états périmés.

        Appelée à chaque démarrage de flux plutôt que par une tâche planifiée :
        la table est minuscule et l'app n'a pas de Celery. Un état périmé n'est
        pas dangereux (il est refusé à la consommation), juste encombrant.
        """
        cutoff = timezone.now() - cls.TTL
        deleted, _ = cls.objects.filter(created_at__lt=cutoff).delete()
        return deleted


class TrustedClient(models.Model):
    """Une app du lab autorisée à réclamer les jetons amont de ses utilisateurs.

    C'est la liste blanche `azp` du Verrou 2 (cf. api/authentication.py), sortie
    du `.env` pour vivre en base et être tenue depuis l'interface par les mêmes
    devs qui déposent les identifiants des sites.

    **Pourquoi ce n'est pas un affaiblissement.** La population qui édite cette
    table (`OAUTH_HUB_ADMIN_GROUPS`, cf. permissions.IsVaultAdmin) détient déjà
    strictement plus : elle écrit `client_id`/`client_secret` et surtout
    `authorization_url`/`token_url` de chaque Provider — donc elle peut déjà
    détourner l'aller-retour OAuth de tout le lab vers un site qu'elle contrôle.
    Autoriser un client de plus ne lui ouvre rien qu'elle ne puisse déjà obtenir.
    Ce qui change, c'est le **délai** : autoriser ou surtout **révoquer** une app
    ne demande plus d'éditer un `.env` et de recréer un conteneur, ce qui rend la
    révocation immédiate au lieu d'être remise à plus tard.

    Trois invariants tiennent la propriété de sécurité, et aucun n'est éditable :

    1. **Le client d'oauth-hub lui-même est toujours autorisé**, en dur, sans
       ligne en base — sinon une suppression malheureuse verrouillerait
       l'interface qui sert à réparer la liste. Il n'y a donc aucun état d'où on
       ne puisse pas revenir.
    2. **`RESERVED_CLIENT_IDS` n'est jamais autorisable**, et le filtre est
       appliqué ici — pas seulement dans le sérialiseur : une ligne insérée
       directement en base (psql, fixture, import) reste inerte. C'est ce qui
       préserve mot pour mot la règle du lab « `admin-cli` n'y figure jamais »,
       le realm l'exposant en client public avec password grant.
    3. **Aucun cache.** La vérification lit la table à chaque requête : un PK
       lookup sur une table d'une poignée de lignes, contre une révocation qui
       prend effet à la requête suivante. Un cache mémoire, même court, serait
       par processus gunicorn — donc une révocation resterait partiellement sans
       effet pendant sa durée, silencieusement.
    """

    #: Clients intégrés du realm — jamais des apps du lab, et `admin-cli` est
    #: l'exact contournement contre lequel le contrôle `azp` existe.
    RESERVED_CLIENT_IDS = frozenset({
        'admin-cli',
        'security-admin-console',
        'account',
        'account-console',
        'broker',
        'realm-management',
    })

    client_id = models.CharField(
        primary_key=True, max_length=255,
        help_text="Le `client_id` Keycloak de l'app appelante, tel quel.",
    )
    description = models.CharField(
        max_length=255, blank=True,
        help_text="À quoi sert cette app, et qui l'a demandée.",
    )
    enabled = models.BooleanField(
        default=True,
        help_text=(
            "Décocher coupe l'accès immédiatement sans perdre la fiche — "
            "préférable à une suppression pour une coupure temporaire."
        ),
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.EmailField(max_length=255, blank=True)

    class Meta:
        db_table = 'trusted_clients'
        ordering = ['client_id']

    def __str__(self) -> str:
        return self.client_id

    @classmethod
    def is_trusted(cls, azp: str) -> bool:
        """Ce client a-t-il le droit d'appeler cette API ?

        Ordre volontaire : le socle en dur d'abord (l'interface d'oauth-hub
        répond même si la table est vide), la liste réservée ensuite (elle prime
        sur toute ligne en base), la base en dernier.
        """
        if not azp:
            return False
        if azp == settings.KEYCLOAK_CLIENT_ID:
            return True
        if azp in cls.RESERVED_CLIENT_IDS:
            return False
        return cls.objects.filter(pk=azp, enabled=True).exists()


# ══════════════════════════════════════════════════════════════════════════════
# Fournisseurs « clés fixes » (chantier modal-ia, I1.1)
# ══════════════════════════════════════════════════════════════════════════════
#
# Le jeton du COMPTE de l'utilisateur chez le fournisseur (UserCredential) ne
# quitte jamais oauth-hub, sauf vers son exécuteur interne (I2), en mémoire.
# Ce qu'une app reçoit (I1.5) est une clé d'accès restreinte, propre à un
# couple (utilisateur, app) : Activation.key_id / key_secret.

class UserCredential(models.Model):
    """Les clés fixes d'un utilisateur pour un fournisseur `static_keys`.

    `secret_encrypted` porte **tous** les champs (`credential_fields`) en un seul
    bloc JSON chiffré : une colonne lisible par champ dirait au moins lesquels
    sont remplis. Rattaché au `sub` Keycloak (immuable), pas à l'email.
    """

    provider = models.ForeignKey(Provider, on_delete=models.CASCADE, related_name='credentials')
    owner_sub = models.CharField(max_length=255)
    owner_uid = models.CharField(max_length=255, blank=True)
    owner_email = models.EmailField(max_length=255, blank=True)
    label = models.CharField(max_length=120, blank=True)
    secret_encrypted = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    cost_month_usd = models.FloatField(null=True, blank=True)
    cost_at = models.DateTimeField(null=True, blank=True)
    # Relevé de consommation en cours chez l'exécuteur (au plus un à la fois).
    billing_job_id = models.CharField(max_length=64, blank=True)
    # Le fournisseur a refusé cette clé (401) pendant un appel relayé : à remplacer.
    refused = models.BooleanField(default=False)

    class Meta:
        db_table = 'user_credentials'
        constraints = [
            models.UniqueConstraint(fields=['provider', 'owner_sub'], name='uniq_credential_per_user'),
        ]

    def __str__(self) -> str:
        return f'{self.owner_uid or self.owner_sub} → {self.provider_id}'

    @property
    def secret(self) -> dict:
        import json
        return json.loads(crypto.decrypt(self.secret_encrypted) or '{}')

    @secret.setter
    def secret(self, value: dict) -> None:
        import json
        self.secret_encrypted = crypto.encrypt(json.dumps(value, separators=(',', ':')))


class AppDefinition(models.Model):
    """Ce qu'une app du lab demande (son `lab-ai.json`, I1.4), validé contre le catalogue."""

    app = models.CharField(max_length=63)
    provider = models.ForeignKey(Provider, on_delete=models.CASCADE, related_name='app_definitions')
    service_client = models.CharField(max_length=255)
    frontend_client = models.CharField(max_length=255)
    definition = models.JSONField()
    sha256 = models.CharField(max_length=64)
    registered_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'app_definitions'
        ordering = ['app']
        constraints = [
            models.UniqueConstraint(fields=['app', 'provider'], name='uniq_definition_per_app'),
        ]

    def __str__(self) -> str:
        return f'{self.app} ({self.provider_id})'


class Activation(models.Model):
    """L'IA d'une app activée par un utilisateur, dans SON compte (D1, D2).

    L'existence de la ligne est le consentement de l'utilisateur : c'est elle qui
    permet au compte de service de l'app d'obtenir la clé en son nom (I1.5).
    Désactiver la supprime.
    """

    BUILDING, READY, ERROR, OUTDATED, STOPPING = 'building', 'ready', 'error', 'outdated', 'stopping'
    STATES = [(s, s) for s in (BUILDING, READY, ERROR, OUTDATED, STOPPING)]

    provider = models.ForeignKey(Provider, on_delete=models.CASCADE, related_name='activations')
    app = models.CharField(max_length=63)
    owner_sub = models.CharField(max_length=255)
    owner_uid = models.CharField(max_length=255, blank=True)
    owner_email = models.EmailField(max_length=255, blank=True)
    state = models.CharField(max_length=10, choices=STATES)
    definition_sha256 = models.CharField(max_length=64, blank=True)
    environment = models.CharField(max_length=80)
    endpoints = models.JSONField(default=dict, blank=True)
    key_id = models.CharField(max_length=200, blank=True)
    key_secret_encrypted = models.TextField(blank=True, default='')
    error_code = models.CharField(max_length=40, null=True, blank=True)
    job_id = models.CharField(max_length=64, null=True, blank=True)
    # Ce que fait le job en cours (`build`, `destroy`) — pour savoir quoi faire
    # de son résultat. Un `rotate` est synchrone et n'y passe pas.
    job_op = models.CharField(max_length=10, blank=True)
    # Dernier état relevé chez le fournisseur (`GET /api/ai/<app>/runtime`) : codes fixes seulement.
    # Écrit par `QuerySet.update()` : ni `updated_at` ni le suivi d'un build n'en dépendent.
    runtime = models.JSONField(null=True, blank=True)
    runtime_error = models.CharField(max_length=40, blank=True, default='')
    runtime_at = models.DateTimeField(null=True, blank=True)
    runtime_job_id = models.CharField(max_length=64, blank=True, default='')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'ai_activations'
        ordering = ['app']
        constraints = [
            models.UniqueConstraint(fields=['provider', 'app', 'owner_sub'], name='uniq_activation'),
        ]

    def __str__(self) -> str:
        return f'{self.app} pour {self.owner_uid or self.owner_sub} ({self.state})'

    @property
    def key_secret(self) -> str:
        return crypto.decrypt(self.key_secret_encrypted)

    @key_secret.setter
    def key_secret(self, value: str) -> None:
        self.key_secret_encrypted = crypto.encrypt(value or '')


class AiChoice(models.Model):
    """Le fournisseur relayé qu'un utilisateur a choisi pour l'IA d'une app.

    Pas de ligne : le fournisseur de la définition (Modal), avec son `Activation`. Comme
    elle, la ligne est le consentement : l'app peut appeler ce fournisseur en son nom.
    """

    app = models.CharField(max_length=63)
    owner_sub = models.CharField(max_length=255)
    provider = models.ForeignKey(Provider, on_delete=models.CASCADE, related_name='choices')
    model = models.CharField(max_length=100)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'ai_choices'
        constraints = [
            models.UniqueConstraint(fields=['app', 'owner_sub'], name='uniq_ai_choice'),
        ]

    def __str__(self) -> str:
        return f'{self.app} pour {self.owner_sub} → {self.provider_id}'


class KeyHandoff(models.Model):
    """Journal : chaque remise de clé et chaque opération sur le compte d'un utilisateur."""

    KINDS = [(k, k) for k in ('key', 'credential_put', 'build', 'destroy', 'rotate', 'choice')]

    at = models.DateTimeField(auto_now_add=True)
    provider = models.CharField(max_length=64)
    app = models.CharField(max_length=63, blank=True)
    owner_uid = models.CharField(max_length=255, blank=True)
    azp = models.CharField(max_length=255, blank=True)
    kind = models.CharField(max_length=20, choices=KINDS)
    ok = models.BooleanField()
    code = models.CharField(max_length=40, blank=True)

    class Meta:
        db_table = 'key_handoffs'
        ordering = ['-at']


# ══════════════════════════════════════════════════════════════════════════════
# Envoi d'emails : un compte SMTP par personne, un compte de repli pour le lab
# ══════════════════════════════════════════════════════════════════════════════

class SmtpAccount(models.Model):
    """Un compte d'envoi : celui d'une personne (rattaché à son `sub`), ou celui de repli du lab."""

    USER, FALLBACK = 'user', 'fallback'

    kind = models.CharField(max_length=10, choices=[(USER, USER), (FALLBACK, FALLBACK)])
    # Vide pour le repli : la contrainte d'unicité n'en permet donc qu'un.
    owner_sub = models.CharField(max_length=255, blank=True, default='')
    owner_uid = models.CharField(max_length=255, blank=True, default='')
    host = models.CharField(max_length=253)
    port = models.PositiveIntegerField()
    security = models.CharField(max_length=10)
    username = models.CharField(max_length=254, blank=True, default='')
    password_encrypted = models.TextField(blank=True, default='')
    from_email = models.CharField(max_length=320)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.CharField(max_length=255, blank=True, default='')
    # Dernier envoi, écrits par `QuerySet.update()` : `updated_at` ne bouge pas.
    last_ok_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=400, blank=True, default='')
    last_error_at = models.DateTimeField(null=True, blank=True)
    last_test_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'smtp_accounts'
        constraints = [
            models.UniqueConstraint(fields=['kind', 'owner_sub'], name='uniq_smtp_account'),
        ]

    def __str__(self) -> str:
        return f'{self.kind} {self.owner_uid}'.strip()

    def as_dict(self) -> dict:
        """Avec le mot de passe en clair : pour `smtp.validate` et `smtp.send` seulement."""
        return {'host': self.host, 'port': self.port, 'security': self.security,
                'username': self.username, 'from_email': self.from_email,
                'password': crypto.decrypt(self.password_encrypted)}


class MailApp(models.Model):
    """Une app du lab autorisée à envoyer des emails par oauth-hub, et son propriétaire."""

    app = models.CharField(primary_key=True, max_length=63)
    # Compte de service qui appelle (`<app>-admin`), et client du frontend dont viennent les
    # jetons d'utilisateurs présentés comme preuve de « la personne connectée ».
    service_client = models.CharField(max_length=255, unique=True)
    frontend_client = models.CharField(max_length=255)
    owner_uid = models.CharField(max_length=255)
    enabled = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.CharField(max_length=255, blank=True, default='')

    class Meta:
        db_table = 'mail_apps'
        ordering = ['app']

    def __str__(self) -> str:
        return self.app


class MailLog(models.Model):
    """Journal des envois. Ni destinataire, ni objet, ni contenu : seulement de quoi compter."""

    at = models.DateTimeField(auto_now_add=True, db_index=True)
    app = models.CharField(max_length=63)
    source = models.CharField(max_length=10, blank=True)
    account_uid = models.CharField(max_length=255, blank=True)
    recipients = models.PositiveIntegerField()
    ok = models.BooleanField()
    code = models.CharField(max_length=40, blank=True)

    class Meta:
        db_table = 'mail_log'
        ordering = ['-at']
