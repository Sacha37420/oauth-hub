# Feuille de route — oauth-hub

Ce fichier est lu par une machine : `validate-app.sh` refuse de déployer s'il manque ou s'il ne
contient aucun lot au format ci-dessous, et `app-test.sh` lit la commande de test. Garder les titres
tels quels.

Service du cadriciel, livré avant l'obligation de feuille de route : le Lot 1 résume l'existant.
Les lots suivants viennent de l'analyse du 2026-10-31 (vue d'ensemble : `to_do_global.md` à la
racine du dépôt du lab). [C] constaté, [D] déduit.

## Commande de test
python manage.py test

## Lot 1 — Existant : coffre des sites, liaison des comptes, remise de jetons   ·   statut : livré
**Objectif :** identifiants OAuth2 des sites externes (GitHub, GitLab…), et remise d'un jeton au nom
de l'utilisateur aux apps de la liste blanche (`TrustedClient`, éditée dans l'interface).
**Tâches :**
- [x] Neuf défauts du chantier tests corrigés (`chantiers/tests/rapports/hub-craft.md`) : écriture
  depuis l'interface seulement, slug en lecture seule, `return_url` avec antislash refusée, site désactivé → 403…
**Tests à passer avant de clore le lot :**
- [x] 98 tests backend (`test_flux`, `test_coffre`, `test_jeton`, `test_serrure`) ; `cloisonnement.spec.ts`
**Vérifié le :** 2026-10-31 — relevé par lecture (version en service = `423744f`), tests non rejoués.

## Lot 2 — Polices en chemin relatif   ·   statut : livré
**Objectif :** les polices Foyer se chargent.
**Constat [C] :** `styles.scss:3-11` utilise `url("/assets/fonts/…")`, et `https://<domaine>/assets/fonts/…` répond 404.
**Tâches :**
- [x] `url("assets/fonts/…")`, comme dans storage et app-builder
**Tests à passer avant de clore le lot :**
- [x] Les URL du CSS compilé sont relatives et répondent 200 ; police chargée en navigateur ; cloisonnement 3/3 — vérifié le 2026-11-01 (lab-runner, `e2e_member`)
**Vérifié le :** 2026-11-01 — non déployé. Image `oauth-hub-frontend:candidat` : CSS compilé en `url("./media/…woff2")` (relatif). 200 en service et navigateur : après déploiement.
Statut passé à « livré » le 2026-11-08 (relecture de nuit) : tâche et test cochés, test en navigateur fait le 2026-11-01 (commit `271ec72`), mis en service le même jour (section « Mise en service » plus bas).

## Lot 3 — Référence d'API complète   ·   statut : livré
**Objectif :** une app consommatrice trouve tout dans le README.
**Constat [C] :**
- La référence (`README.md:570-588`) ne liste pas `/api/trusted-clients/` et ne mentionne pas le 403
  « site désactivé ».
- Elle dit « devs » pour l'écriture d'un site, désormais réservée à l'interface.
- Elle renvoie vers `/api/docs/`, en 404 hors DEBUG (l. 590).
- § Tests ne donne pas la commande backend.
**Tâches :**
- [x] Corriger ces cinq points (travail de nuit du 2026-11-08 : routes `/api/trusted-clients/`, 403
  « site désactivé », écriture « depuis l'interface d'oauth-hub » (`WritableFromHubOnly`), `/api/docs/`
  en DEBUG seulement, commande des tests backend ; en plus : `OAUTH_HUB_FRONTEND_PUBLIC_URL` ajoutée
  aux variables, « sauvegarde de `devdb` » → base `lab`)
**Tests à passer avant de clore le lot :**
- [x] Relecture contre `api/urls.py`
**Vérifié le :** 2026-11-08 — relecture de la référence contre `backend/api/urls.py` (routeur `providers`
et `trusted-clients`, routes explicites), `backend/api/views.py` (`TokenView`, 403 l. 544),
`backend/api/permissions.py` (`WritableFromHubOnly`), `backend/config/urls.py:28` (DEBUG),
`backend/config/settings.py:107-138`. Documentation seule, aucun code changé.

## Lot 4 — Durcissement front et jetons courts   ·   statut : en cours
**Objectif :** gabarit front aligné (T3) ; Ⓟ jetons GitHub à durée limitée.
**Tâches :**
- [x] `tokenBases()` ; `redirectUri` limité à l'origine et au préfixe ; PKCE (chantier failles, I2) ; ports liés à `${LAB_BIND_ADDR:-127.0.0.1}` (I1)
- [ ] Ⓟ GitHub App plutôt qu'OAuth App : les jetons d'une OAuth App n'expirent pas (`README.md:645-668`)
- [ ] Ⓟ Pour un site désactivé, le statut garde `connected: true` : à garder ou à changer
- [ ] Pages `home` et `profile` du gabarit : à fusionner ou à retirer
**Tests à passer avant de clore le lot :**
- [x] Connexion et lien direct en navigateur ; aucun jeton envoyé vers une autre origine (`page.route`) — vérifié le 2026-11-01 (lab-runner, `e2e_member`)
**Vérifié le :** 2026-11-01 — non déployé (première tâche seulement). `bash chantiers/tests/essai.sh oauth-hub` : 98 tests OK ; image `oauth-hub-frontend:candidat` construite (`S256` dans le bundle) ; `docker compose config` : `host_ip: 127.0.0.1`.

## Lot 5 — IA par fournisseur « clés fixes » (Modal), chantier `modal-ia`   ·   statut : livré
**Objectif :** contrat `chantiers/modal-ia/CONTRAT.md` v6, I1 et I2 : fournisseur générique
`static_keys` (graine `modal`), « Mes clés », « Mes IA », définitions d'apps, remise de clé, exécuteur
`oauth-hub-modal`.
**Tâches :**
- [x] Modèles et migrations `0004`/`0005` ; `OAUTH_HUB_AI_APPS` (comptes de service, frontends) ; `LabUserOnly`
- [x] Routes I1.3 à I1.5 (`api/views_ai.py`), client de l'exécuteur (`api/runner.py`), catalogue (`api/catalogue.py`)
- [x] Exécuteur `modal/runner/` et gabarits `modal/kinds/{chat,ocr,image}` ; service `modal` du compose
- [x] Pages « Mes clés » (`/keys`) et « Mes IA » (`/ai`)
- [ ] Ⓟ Premier build réel chez Modal (architecte) : URL avant le premier conteneur, `proxy-tokens allow` sans RBAC, `billing summary` sur le plan Starter
**Tests à passer avant de clore le lot :**
- [x] `bash chantiers/tests/essai.sh oauth-hub` (backend, dont `api/tests/test_ia.py`)
- [x] `cd modal && python3 -m unittest discover -s runner/tests -t .` (exécuteur, faux `modal`)
- [x] `cd frontend && npm ci && npx ng build`
**Vérifié le :** 2026-12-12 — 182 tests backend OK, 49 tests de l'exécuteur OK, build Angular OK.
Déployé le 2026-12-12 (`389467d`, PR #6).

## Lot 6 — Lisibilité côté utilisateur (contrat modal-ia v7.1)   ·   statut : livré
**Objectif :** contrat `chantiers/modal-ia/CONTRAT.md` v7, § 9 et § 9.1 : `title` des définitions
d'apps (I1.4 v7) ; pages « Mes clés », « Mes IA » et accueil qui expliquent le compte, l'ordre, le
coût, la vraie portée d'un jeton Modal et chaque échec.
**Tâches :**
- [x] `title` facultatif (1 à 60 caractères, sans `<`/`>`) accepté par `api/catalogue.py` et
  `modal/runner/catalogue.py`, gardé avec la définition, hors empreinte (aucune activation `outdated`
  pour un titre), rendu par `GET /api/ai/` (repli : `app`), affiché à la place du slug
- [x] « Mes clés » : pas-à-pas numéroté (compte Starter, limite de dépense, jeton à durée limitée,
  coller, activer), portée honnête du jeton, Token ID visible et Token Secret masqué
- [x] « Mes IA » : renvoi à « Mes clés », « Activer » grisé sans jeton, coût par carte d'après le GPU
  (`pages/ia-textes.ts`, prix daté), bandeau du lien profond avec le titre, crédit épuisé
- [x] Une phrase et un geste par `error_code` (exécuteur et routes), code brut en petit ; étapes des jobs lisibles
- [x] Accueil : entrée « IA du lab (Modal) » vers « Mes clés » et « Mes IA »
- [x] README (tests, variables, seuil `>=`, `title`) ; libellé du catalogue de `qwen2.5-coder-7b-instruct`
- [x] v7.1 : 409 `not_ready` d'une activation `ready`/`outdated` en cours de job ⇒ `state: "building"` (jamais `ready`)
**Tests à passer avant de clore le lot :**
- [x] `bash chantiers/tests/essai.sh oauth-hub` (dont `TitreV7Tests`, `NotReadyPendantUnJobV71Tests`)
- [x] `cd modal && python3 -m unittest discover -s runner/tests -t .` (dont `TitreDeDefinitionTests`)
- [x] `cd frontend && npm ci && npx ng build`
**Vérifié le :** 2026-12-12 — non déployé. 189 tests backend OK, 55 tests de l'exécuteur OK, build Angular OK
(seuls avertissements : budgets SCSS d'`app.scss` et de `providers`, préexistants). Pages non vues en navigateur réel.

## Lot 7 — État du modèle chez Modal   ·   statut : livré
**Objectif :** une app peut dire à l'utilisateur où en est son modèle (éteint, attente d'un GPU, démarrage et phase, prêt, planté et pourquoi) au lieu de « réessayez dans une minute ».
**Tâches :**
- [x] Exécuteur : opération `runtime` (`modal/runner/runtime.py`), lecture seule, codes d'une liste fermée, journaux du conteneur ni rendus ni recopiés ; file à part (un build ne la bloque pas)
- [x] `GET /api/ai/<app>/runtime` (interface d'oauth-hub, ou frontend de l'app pour soi) : ne bloque jamais, un relevé au plus toutes les 15 s ; migration `0007`
**Tests à passer avant de clore le lot :**
- [x] `api/tests/test_runtime.py`, `modal/runner/tests/test_runtime.py`
- [ ] Ⓟ Relevé réel : les motifs lus dans les journaux de vLLM et de Modal viennent de la documentation et du code, pas d'un vrai démarrage
**Vérifié le :** 2026-12-30 — non déployé. 213 tests backend OK ; 111 tests de l'exécuteur OK (17 sautés, FastAPI absent).

## Lot 8 — IA au choix : Modal, Mistral ou Albert   ·   statut : livré
**Objectif :** pour une app qui l'accepte, chacun choisit le fournisseur et le modèle de son IA ; l'app ne change pas de client et ne voit jamais la clé du compte.
**Tâches :**
- [x] Fournisseurs relayés (`api_base`, `chat_models`), fiches Mistral et Albert (migrations `0008`, `0009`)
- [x] `alternatives` dans `lab-ai.json`, `PUT /api/ai/<app>/choice`, relais `…/relay/v1/chat/completions` par ticket signé de 300 s
- [x] « Mes clés » et « Mes IA » : dépôt de la clé, choix du fournisseur et du modèle, clé refusée signalée
**Tests à passer avant de clore le lot :**
- [x] `api/tests/test_relais.py` ; `ng build`
- [ ] Ⓟ Appel réel avec une clé Mistral et une clé Albert (le contrôle d'une clé fausse a été vu répondre 401 chez les deux ; `json_schema` chez Albert jamais éprouvé)
- [x] Les deux pages dans un navigateur, vrai oauth-hub et vrai robot-lab (Mistral et Keycloak simulés) : clé refusée, clé acceptée, choix du modèle, appels relayés
**Vérifié le :** 2026-12-30 — non déployé. 232 tests backend OK (1 sauté).

## Lot 9 — Envoi d'emails : un SMTP par personne, un repli pour le lab   ·   statut : livré
**Objectif :** décision du propriétaire du 2026-12-30 : le SMTP se règle dans oauth-hub, une fois ; les apps envoient par oauth-hub sans voir de mot de passe.
**Tâches :**
- [x] Comptes chiffrés (`SmtpAccount`, migration `0010`), compte de repli réservé à `admins`, essai vers sa propre adresse
- [x] `POST /api/mail/send` : compte de service de l'app, jeton de la personne en preuve ; ordre personne, propriétaire, repli
- [x] Page « Mon email » (`/email`)
**Hors de ce lot (autres dépôts) :** `lab-admin` (« Nouvel utilisateur »), Keycloak (« mot de passe oublié »), `restauration`, `pro-domicile`, retrait des profils SMTP du moteur.
**Tests à passer avant de clore le lot :**
- [x] `api/tests/test_smtp.py` (vrai serveur SMTP local) ; `ng build`
- [ ] Ⓟ Envoi réel par Gmail depuis la page, après déploiement
**Vérifié le :** 2026-12-30 — non déployé. 262 tests backend OK (1 sauté).

## Mise en service — chantier « failles » (2026-11-01)
Les mentions « non déployé » ci-dessus datent d'avant cette mise en service. Image construite pendant
que l'ancienne tournait, `scripts/app-test.sh` : 98 tests OK, puis `up -d --no-build` ; ports
publiés sur `127.0.0.1` ; client Keycloak passé en PKCE S256 exigé, URI de retour réduites à celles de
l'app (`create-app-client.sh --pkce --prune-uris`) ; cloisonnement `lab-runner` 3/3 avant et après le durcissement du client, puis de nouveau 3/3 sur Keycloak 26.8.1.
Restent les vérifications en navigateur réel notées dans les lots (images, coffres de clés, envois).
