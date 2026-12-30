"""
Settings pour Oauth Hub.
Les variables sensibles sont lues depuis le fichier .env via python-decouple.
"""
from decouple import config

# ── Sécurité ──────────────────────────────────────────────────────────────────
SECRET_KEY = config('SECRET_KEY', default='django-insecure-oauth_hub-change-in-production')
DEBUG = config('DEBUG', default=False, cast=bool)
ALLOWED_HOSTS = config('ALLOWED_HOSTS', default='*').split(',')

# ── Reverse proxy (Caddy) ──────────────────────────────────────────────────────
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
USE_X_FORWARDED_HOST = True
FORCE_SCRIPT_NAME = config('SCRIPT_NAME', default='')

import os
# ── Applications ──────────────────────────────────────────────────────────────
# ── Répertoires de templates ──────────────────────────────────────────────────
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INSTALLED_APPS = [
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'rest_framework',
    'corsheaders',
    'drf_spectacular_sidecar',
    'drf_spectacular',
    'api',
]

# ── Middleware ─────────────────────────────────────────────────────────────────
MIDDLEWARE = [
    'corsheaders.middleware.CorsMiddleware',
    'django.middleware.common.CommonMiddleware',
]

ROOT_URLCONF = 'config.urls'
WSGI_APPLICATION = 'config.wsgi.application'

# ── Base de données ────────────────────────────────────────────────────────────
_DB_SCHEMA = config('DB_SCHEMA', default='oauth_hub')

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'HOST':     config('DB_HOST',     default='postgres'),
        'PORT':     config('DB_PORT',     default=5432, cast=int),
        'NAME':     config('DB_NAME',     default='devdb'),
        'USER':     config('DB_USER',     default='devuser'),
        'PASSWORD': config('DB_PASSWORD', default='devpassword'),
        'OPTIONS': {
            # Isole les tables dans le schéma dédié à cette application.
            'options': f'-c search_path={_DB_SCHEMA},public',
        },
    }
}

DB_SCHEMA = _DB_SCHEMA
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'
USE_TZ = True

# ── Django REST Framework ──────────────────────────────────────────────────────
REST_FRAMEWORK = {
    'DEFAULT_SCHEMA_CLASS': 'drf_spectacular.openapi.AutoSchema',
    'DEFAULT_AUTHENTICATION_CLASSES': [
        'api.authentication.KeycloakJWTAuthentication',
    ],
    'DEFAULT_PERMISSION_CLASSES': [
        'rest_framework.permissions.IsAuthenticated',
        # Refuse le compte de service d'une app à IA et le frontend d'une app à
        # IA non listée dans « Apps autorisées » : eux n'ouvrent que les deux
        # routes d'IA qui les déclarent (api/views_ai.py).
        'api.permissions.LabUserOnly',
    ],
}

# ── Keycloak ───────────────────────────────────────────────────────────────────
KEYCLOAK_ISSUER_URI = config(
    'KEYCLOAK_ISSUER_URI',
    default='http://keycloak:8080/realms/ssolab',
)
KEYCLOAK_CLIENT_ID = config('KEYCLOAK_CLIENT_ID', default='swagger-ui')
# Groupes autorisés à utiliser l'API, séparés par des virgules. Vide ⇒ tout
# jeton est refusé (api/authentication.py). Renseigné par create-app-client.sh
# à partir de --require-group.
KEYCLOAK_REQUIRED_GROUPS = config('KEYCLOAK_REQUIRED_GROUPS', default='')

# Clients Keycloak autorisés à appeler cette API (claim `azp`). oauth-hub existe
# pour être appelée par d'AUTRES apps au nom de leurs utilisateurs : l'égalité
# stricte `azp == KEYCLOAK_CLIENT_ID` du template les bloquerait toutes. Même
# mécanisme que `storage` (cf. CLAUDE.md, « Verrou 2 généralisé »), à une
# différence près :
#
# ⚠ **Cette variable n'est plus lue à l'exécution.** La liste vit en base
# (api.models.TrustedClient) et s'édite depuis la page « Apps autorisées » de
# l'interface — modifier la valeur ci-dessous et recréer le conteneur n'a donc
# plus aucun effet sur les autorisations. Elle ne sert qu'une fois, comme graine
# de la migration 0003 sur une base qui n'a pas encore de table : c'est ce qui a
# permis de reprendre la liste existante sans la ressaisir. La conserver ici
# évite en plus qu'un ancien `.env` ne perde silencieusement son contenu au
# premier déploiement.
KEYCLOAK_TRUSTED_CLIENTS_SEED = {
    c.strip()
    for c in config('KEYCLOAK_TRUSTED_CLIENTS', default=KEYCLOAK_CLIENT_ID).split(',')
    if c.strip()
}

# ── Coffre OAuth ───────────────────────────────────────────────────────────────
# Clé Fernet chiffrant les client_secret des sites ET les jetons amont des
# utilisateurs (cf. api/crypto.py). Générée par scripts/init-secrets.sh.
OAUTH_HUB_ENCRYPTION_KEY = config('OAUTH_HUB_ENCRYPTION_KEY', default='')

# Groupes autorisés à déposer/modifier les identifiants d'un site. Distinct du
# cloisonnement d'accès à l'app : tout membre du lab connecte ses comptes, seuls
# ces groupes-là touchent aux identifiants partagés.
OAUTH_HUB_ADMIN_GROUPS = config('OAUTH_HUB_ADMIN_GROUPS', default='developers')

# Administrateurs du lab : compte d'envoi de repli et liste des apps qui peuvent envoyer.
OAUTH_HUB_LAB_ADMIN_GROUPS = {
    g.strip() for g in config('OAUTH_HUB_LAB_ADMIN_GROUPS', default='admins').split(',') if g.strip()
}
# Emails qu'une même app peut envoyer en une heure (échecs compris).
OAUTH_HUB_MAIL_MAX_PER_HOUR = config('OAUTH_HUB_MAIL_MAX_PER_HOUR', default=100, cast=int)

# ── IA par fournisseur « clés fixes » (chantier modal-ia, I1, I2) ─────────────
# Apps du lab qui déclarent une IA : `<service_client>:<app>:<frontend_client>`,
# séparés par des virgules. Le `service_client` (compte de service `<app>-admin`)
# est accepté sans email ni groupes, mais n'ouvre QUE l'enregistrement de la
# définition de son app (I1.4) et la remise de la clé de son app au nom d'un
# utilisateur qui l'a activée (I1.5). Le `frontend_client` permet à un
# utilisateur de cette app d'obtenir SA clé pour cette app, et rien d'autre.
OAUTH_HUB_AI_APPS = {}
for _triple in config('OAUTH_HUB_AI_APPS', default='').split(','):
    _parts = [p.strip() for p in _triple.split(':')]
    if len(_parts) == 3 and all(_parts):
        OAUTH_HUB_AI_APPS[_parts[0]] = {'app': _parts[1], 'frontend_client': _parts[2]}

# Clé partagée avec l'exécuteur `oauth-hub-modal` (en-tête X-Runner-Key).
OAUTH_HUB_RUNNER_KEY = config('OAUTH_HUB_RUNNER_KEY', default='')
# Exécuteurs internes, indexés par `Provider.runner` : aucune branche sur le
# slug d'un fournisseur, c'est la donnée en base qui choisit l'exécuteur.
OAUTH_HUB_RUNNERS = {
    'modal': {
        'url': config('OAUTH_HUB_MODAL_RUNNER_URL', default='http://oauth-hub-modal:8080'),
        # Copié dans l'image du backend (docker-compose.yml, additional_contexts).
        'catalogue': config('OAUTH_HUB_MODAL_CATALOGUE', default='/srv/modal/catalogue.json'),
        # Au-delà, plus aucune clé n'est remise (409 budget_reached, D3-c).
        'cap_usd': config('OAUTH_HUB_MODAL_CAP_USD', default=28.0, cast=float),
        # Crédit gratuit du mois (plan Starter), pour l'affichage « x $ / 30 $ ».
        'credit_usd': config('OAUTH_HUB_MODAL_CREDIT_USD', default=30.0, cast=float),
    },
}
# Adresse de ce backend pour les autres apps du lab (réseau interne) : base du relais remise
# avec la clé d'un fournisseur relayé (api/views_relay.py).
OAUTH_HUB_INTERNAL_URL = config('OAUTH_HUB_INTERNAL_URL', default='http://oauth-hub-backend:8000')
# Consommation relue au plus une fois par heure (D3-c).
OAUTH_HUB_BILLING_MAX_AGE_S = 3600

# URLs publiques — servent à construire l'URI de rappel enregistrée côté site et
# le lien de connexion renvoyé aux apps tierces. Dérivées de DOMAIN, jamais
# codées en dur ; surchargeables pour un déploiement atypique.
_DOMAIN = config('DOMAIN', default='CHANGE_ME')
_HAS_DOMAIN = bool(_DOMAIN) and _DOMAIN != 'CHANGE_ME'

OAUTH_HUB_BACKEND_PUBLIC_URL = config(
    'OAUTH_HUB_BACKEND_PUBLIC_URL',
    default=(
        f'https://{_DOMAIN}/oauth-hub-api' if _HAS_DOMAIN
        else config('BACKEND_URL', default='http://localhost:8100')
    ),
)
OAUTH_HUB_FRONTEND_PUBLIC_URL = config(
    'OAUTH_HUB_FRONTEND_PUBLIC_URL',
    default=(
        f'https://{_DOMAIN}/oauth-hub' if _HAS_DOMAIN
        else config('FRONTEND_URL', default='http://localhost:4215')
    ),
)

# Hôtes acceptés dans `return_url` (anti-open-redirect, cf. api/views.py). La
# boucle locale est toujours acceptée en plus, pour les applications de bureau.
OAUTH_HUB_ALLOWED_RETURN_HOSTS = config(
    'OAUTH_HUB_ALLOWED_RETURN_HOSTS',
    default=(_DOMAIN if _HAS_DOMAIN else 'localhost'),
)
# Prefer building the public issuer from KEYCLOAK_PUBLIC_URL + KEYCLOAK_REALM
# (so we don't introduce a separate KEYCLOAK_PUBLIC_ISSUER_URI variable).
KEYCLOAK_PUBLIC_URL = config('KEYCLOAK_PUBLIC_URL', default=None)
KEYCLOAK_REALM = config('KEYCLOAK_REALM', default=None)

# Construct the issuer URL for the Swagger UI. If both public URL and realm are
# provided, use them to form the WAN-facing issuer (e.g. https://host:port/realms/realm).
# Otherwise fall back to the internal KEYCLOAK_ISSUER_URI value.
if KEYCLOAK_PUBLIC_URL and KEYCLOAK_REALM:
    _KEYCLOAK_ISSUER_FOR_UI = f"{KEYCLOAK_PUBLIC_URL.rstrip('/')}/realms/{KEYCLOAK_REALM}"
else:
    _KEYCLOAK_ISSUER_FOR_UI = KEYCLOAK_ISSUER_URI

SPECTACULAR_SETTINGS = {
    'TITLE': 'Oauth Hub API',
    'DESCRIPTION': 'Documentation interactive OpenAPI/Swagger',
    'VERSION': '1.0.0',
    'SERVE_INCLUDE_SCHEMA': False,
    'SECURITY': [{'BearerAuth': []}],
    'COMPONENTS': {
        'securitySchemes': {
            'BearerAuth': {
                'type': 'oauth2',
                'flows': {
                    'authorizationCode': {
                        'authorizationUrl': f'{_KEYCLOAK_ISSUER_FOR_UI}/protocol/openid-connect/auth',
                        'tokenUrl': f'{_KEYCLOAK_ISSUER_FOR_UI}/protocol/openid-connect/token',
                        'scopes': {
                            'openid': 'OpenID Connect scope',
                            'profile': 'Profile scope',
                            'email': 'Email scope',
                        },
                    }
                }
            }
        }
    },
    # Swagger UI servi localement (paquet drf-spectacular-sidecar, route
    # api/docs/sidecar/ de config/urls.py) — jamais un CDN en `@latest`.
    'SWAGGER_UI_DIST': f'{FORCE_SCRIPT_NAME}/api/docs/sidecar',
    'SWAGGER_UI_FAVICON_HREF': f'{FORCE_SCRIPT_NAME}/api/docs/sidecar/favicon-32x32.png',
    'SWAGGER_UI_OAUTH2_CONFIG': {
        'clientId': KEYCLOAK_CLIENT_ID,
        'usePkceWithAuthorizationCodeGrant': True,
        'scope': 'openid profile email',
        'authorizationUrl': f'{_KEYCLOAK_ISSUER_FOR_UI}/protocol/openid-connect/auth',
        'tokenUrl': f'{_KEYCLOAK_ISSUER_FOR_UI}/protocol/openid-connect/token',
        'oauth2RedirectUrl': f'{FORCE_SCRIPT_NAME}/api/docs/oauth2-redirect.html',
    },
    'POSTPROCESSING_HOOKS': [
        'config.spectacular_hooks.add_bearer_security',
    ],
}

# ── CORS ───────────────────────────────────────────────────────────────────────
# En développement (DEBUG=True), toutes les origines sont autorisées.
# En production, les origines sont dérivées automatiquement depuis SERVER_URL_WAN/LAN + PORT_FRONTEND,
# ou surchargées via CORS_ALLOWED_ORIGINS (comma-separated).
CORS_ALLOW_ALL_ORIGINS = DEBUG

if not DEBUG:
    _cors_explicit = config('CORS_ALLOWED_ORIGINS', default='')
    _cors_list = [s for s in _cors_explicit.split(',') if s]
    if not _cors_list:
        _fport = config('PORT_FRONTEND', default='')
        _wan = config('SERVER_URL_WAN', default='')
        _lan = config('SERVER_URL_LAN', default='')
        _local = config('FRONTEND_URL', default='')
        for _o in [_local,
                   f"{_wan}:{_fport}" if _wan and _fport else '',
                   f"{_lan}:{_fport}" if _lan and _fport else '']:
            if _o and _o not in _cors_list:
                _cors_list.append(_o)
    CORS_ALLOWED_ORIGINS = _cors_list
else:
    CORS_ALLOWED_ORIGINS = []

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [os.path.join(BASE_DIR, 'templates')],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

# ── Journal ────────────────────────────────────────────────────────────────────
# Chaque remise de jeton amont est journalisée (`logger.info`, api/views.py).
# Sans ce réglage, Django ne configure que le logger `django` : un INFO du
# logger `api` n'avait aucun gestionnaire et était jeté, en service comme
# ailleurs (seuls les avertissements sortaient, par le gestionnaire de dernier
# recours de Python). Sortie d'erreur standard, donc `docker logs`.
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'handlers': {
        'console': {'class': 'logging.StreamHandler'},
    },
    'loggers': {
        'api': {'handlers': ['console'], 'level': 'INFO', 'propagate': False},
    },
}
