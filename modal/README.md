# oauth-hub-modal — exécuteur Modal d'oauth-hub

Interface I2 du chantier `modal-ia` (contrat v2). **Seul consommateur : le backend d'oauth-hub.**
Ce fichier décrit le protocole interne exact ; le backend (`backend/api/runner.py`) et l'exécuteur
(`modal/runner/`) l'appliquent tous les deux.

## Ce que contient ce dossier

| Chemin | Rôle |
|---|---|
| `catalogue.json` | **Catalogue fermé** des modèles. Seule source de paramètres d'un déploiement. Copié dans l'image de l'exécuteur et dans celle du backend (`additional_contexts`). |
| `kinds/{chat,ocr,image,recon3d}/app.py` | Gabarits Modal. Seul code jamais déployé chez Modal. Paramétrés **uniquement** par des variables `LAB_*` que l'exécuteur calcule depuis le catalogue. |
| `runner/` | L'exécuteur : serveur HTTP (bibliothèque standard seulement), file de jobs, appels à la CLI `modal` en sous-processus. |
| `Dockerfile` | Image `oauth-hub-modal` (Python 3.12 + `modal` épinglé). |

## Format du catalogue

```json
{"version": 1,
 "models": {"<id>": {"kind": "chat"|"ocr"|"image", "gpu": "L4"|"cpu",
                     "hf_repo": "org/nom", "revision": "<sha git 40 hex>",
                     "size_b": 4.0, "license": "…", "label": "…",
                     "tool_call_parser": "hermes", "max_model_len": 32768}}}
```
`id` : `^[a-z0-9][a-z0-9.-]{0,62}$`. `size_b` ≤ 8. `tool_call_parser` obligatoire pour `chat`,
`max_model_len` obligatoire pour `chat` et `ocr`. Aucun autre champ.

### Sorte `recon3d` (chantier atelier-3d-modal, contrat v3, I1)

Pas un modèle Hugging Face : une recette de calcul épinglée.
```json
{"kind": "recon3d", "gpu": "L4",
 "cuda_base": "nvidia/cuda:<tag>@sha256:<64 hex>", "colmap": "4.2.1", "openmvs": "v2.4.0",
 "license": "…", "label": "…"}
```
Exactement ces champs (`hf_repo`, `revision`, `size_b`, `tool_call_parser`, `max_model_len` refusés) ;
`gpu` = `L4` ; `cuda_base` ~ `^nvidia/cuda:[0-9][0-9a-z.-]*@sha256:[0-9a-f]{64}$` ; `colmap` ~
`^[0-9]+\.[0-9]+\.[0-9]+$` ; `openmvs` ~ `^v[0-9]+\.[0-9]+\.[0-9]+$`. Le backend applique la même
règle au chargement (`backend/api/catalogue.py`) : une entrée hors forme n'est proposable à personne.
Le gabarit exige COLMAP ≥ 4 (options de ligne de commande de COLMAP 4) et une base `-cudnn-` : ONNX
Runtime (points ALIKED, appariement LightGlue) calcule sur le GPU avec cuDNN.

### Variables `LAB_*` posées pour `modal deploy`

| Sorte | Variables (et aucune autre) |
|---|---|
| `chat`, `ocr`, `image` | `LAB_SERVICE`, `LAB_MODEL_ID`, `LAB_HF_REPO`, `LAB_HF_REVISION`, `LAB_GPU`, `LAB_TOOL_CALL_PARSER`, `LAB_MAX_MODEL_LEN` |
| `recon3d` | `LAB_SERVICE`, `LAB_MODEL_ID`, `LAB_GPU`, `LAB_CUDA_BASE`, `LAB_COLMAP`, `LAB_OPENMVS` |

Chaque gabarit revalide ses variables et refuse de s'importer si l'une manque ou est hors forme.

## Définition d'une app (I1.4, reçue du backend)

```json
{"version": 1, "provider": "modal",
 "services": [{"name": "chat", "kind": "chat", "model": "<id du catalogue>"}]}
```
1 à 3 services, noms `^[a-z][a-z0-9-]{0,30}$` uniques, `kind` = celui du modèle au catalogue.
L'exécuteur la **revalide** (défense en profondeur) : définition invalide ⇒ job `failed`,
`error_code: "invalid_definition"`.

## API HTTP (port 8080, réseau interne seulement)

Toute requête porte `X-Runner-Key: <OAUTH_HUB_RUNNER_KEY>` (comparaison à temps constant) ; absente
ou fausse ⇒ `401 {"code": "unauthorized"}`. Corps ≤ 64 Kio, sinon `413 {"code": "too_large"}`.

### `POST /jobs`
```json
{"op": "check"|"build"|"destroy"|"rotate"|"billing"|"runtime",
 "token": {"token_id": "ak-…", "token_secret": "as-…"},
 "environment": "lab-<app>",          // build, destroy, rotate, runtime ; ignoré pour check et billing
 "definition": {…},                   // build, destroy, runtime
 "key_id": "wk-…"}                    // build : ancienne clé à supprimer après la nouvelle (facultatif)
                                      // destroy : clé à supprimer (facultatif) ; rotate : obligatoire
```
- `202 {"job_id": "<hex 32>"}`
- `400 {"code": "invalid", "field": "<champ>"}` (op inconnue, jeton absent ou non-chaîne, environnement
  hors `^lab-[a-z][a-z0-9-]{0,62}$`, `key_id` hors `^wk-[A-Za-z0-9]+$`, champ inconnu)
- `429 {"code": "queue_full"}` : déjà 4 jobs en attente (en plus de celui qui tourne).

### `GET /jobs/<job_id>`
`200 {"job_id", "op", "state": "queued"|"running"|"succeeded"|"failed", "step": str|null,
"result": {…}|null, "error_code": str|null}` · `404 {"code": "not_found"}`.

### `DELETE /jobs/<job_id>` → `204` (oublie le job et son résultat ; le backend l'appelle dès qu'il a
enregistré le résultat). Un job terminé est oublié de lui-même 15 min après sa fin.

### `GET /health` → `200 {"ok": true}` (sans clé ; ne dit rien d'autre).

### Résultats (`result`, état `succeeded`)
| op | result |
|---|---|
| `check` | `{}` |
| `billing` | `{"cost_month_usd": <float>}` (coût mesuré du mois en cours, tout le compte) |
| `build` | `{"endpoints": {"<service>": "https://…"}, "key_id": "wk-…", "key_secret": "ws-…"}` |
| `rotate` | `{"key_id": "wk-…", "key_secret": "ws-…"}` |
| `destroy` | `{}` |
| `runtime` | `{"services": {"<service>": {"state", "phase", "since", "error"}}}` |

`runtime` (`runner/runtime.py`, lecture seule, ne réveille aucun conteneur) — `state` : `stopped`, `pending`
(attente d'un GPU), `starting`, `ready`, `running` (sorte autre que `chat` : prêt ou non, inconnu),
`crashed`, `unknown` ; `phase` (avec `starting`) : `boot`, `download`, `load` ; `since` : ISO 8601 ;
`error` : `gpu_memory`, `model_files`, `startup_timeout`, `engine_failed` (avec `starting` ou `pending` :
échec du démarrage précédent). Les journaux du conteneur servent à choisir un code ; ils ne sont ni
rendus, ni recopiés dans le journal de l'exécuteur.

### Codes d'erreur (`error_code`, état `failed`)
`credential_refused` (Modal refuse le jeton) · `modal_unavailable` (Modal injoignable) ·
`invalid_definition` · `environment_failed` · `deploy_failed` · `url_missing` ·
`proxy_token_failed` · `scope_failed` (`proxy-tokens allow` refusé) · `billing_unavailable` ·
`timeout` · `internal`.

### Étapes (`step`)
`check`, `billing`, `environment`, `deploy:<service>`, `url:<service>`, `proxy_token`, `scope`,
`cleanup`, `stop:<service>`, `containers`, `logs:<service>`.

## Commandes Modal exécutées (vérifiées dans le source de `modal==1.7.0`)

| op | Commandes |
|---|---|
| check | `modal token info` (code 0 ⇒ jeton accepté) |
| billing | `modal billing summary --json` → `metered_cost` |
| build | `modal environment list --json` ; `modal environment create <env>` si absent ; pour chaque service `modal deploy -e <env> /srv/modal/kinds/<kind>/app.py` (délai 1 200 s ; **5 400 s pour `recon3d`**, qui compile COLMAP et OpenMVS avec CUDA dans le build de l'image) ; URL : `python /srv/modal/runner/geturl.py` (`modal.Server.from_name(<service>, "Server", environment_name=<env>).get_url()`) ; `modal workspace proxy-tokens create --name <env> --json` ; `modal workspace proxy-tokens allow <wk> <env>` ; ancienne clé : `modal workspace proxy-tokens delete <wk> -y` |
| rotate | `create`, `allow`, puis `delete` de l'ancienne |
| destroy | `modal app stop <service> -e <env> -y` par service ; `proxy-tokens delete <wk> -y` |
| runtime | `modal container list -e <env> --json` ; par service `modal app logs <service> -e <env> --since 15m --tail 400 [--container <ta>]` |

## Règles de sûreté (non négociables)

- Le jeton du compte Modal n'existe qu'en mémoire du job ; il est passé à `modal` **uniquement** par
  l'environnement du sous-processus (`MODAL_TOKEN_ID`, `MODAL_TOKEN_SECRET`), jamais en argument,
  jamais sur disque, jamais au journal. L'environnement du sous-processus est construit de zéro
  (`PATH`, `HOME` jetable sous `/tmp`, `LANG`, `PYTHONDONTWRITEBYTECODE`, jeton, `LAB_*`) : il
  n'hérite jamais de `OAUTH_HUB_RUNNER_KEY`.
- Toute sortie de `modal` est filtrée avant d'être journalisée : `ak-…`, `as-…`, `wk-…`, `ws-…` et
  les valeurs exactes du jeton deviennent `‹secret›`. Elle n'est **jamais** rendue par l'API.
- Un job à la fois ; file de 4. Exception : `runtime` a sa propre file (un à la fois, file de 4), pour
  que l'état d'un modèle reste lisible pendant un build.
- Gabarits : `min_containers=0`, `max_containers=1`, `scaledown_window=120`, GPU du catalogue,
  **jamais** `unauthenticated=True`.

## Gabarit `recon3d` (API I3 du contrat atelier-3d-modal v3)

Travail asynchrone : `POST /v1/jobs`, `PUT /v1/jobs/<id>/inputs/<nom>`, `POST /v1/jobs/<id>/start`,
`GET /v1/jobs/<id>`, `GET /v1/jobs/<id>/outputs/<nom>`, `DELETE /v1/jobs/<id>`, `GET /v1/health`.
Forme exacte de chaque réponse : docstring de `kinds/recon3d/app.py` et contrat. Choix d'implémentation :

- **Serveur** `Server` (`@app.server`, CPU, image `debian_slim` + FastAPI/uvicorn épinglés) : ne
  calcule rien ; photos et sorties par l'**API distante** du volume `lab-recon3d-work`
  (`batch_upload`, `read_file` — envoi par morceaux —, `remove_file`), jamais monté : aucun
  `reload()` concurrent d'une lecture. État dans le dictionnaire `lab-recon3d-jobs` (clé `<job_id>`) ;
  identifiant du `FunctionCall` sous `call/<job_id>`, écrit par le serveur seul.
- **Calcul** classe `Recon` (GPU L4, 4 cœurs, 16 Gio, 7 200 s, 1 conteneur au plus, arrêt après
  300 s d'inactivité), méthodes `warm` (vide) et `reconstruct`, lancées par `spawn()`. Chaque
  `POST /v1/jobs` lance `warm` : le conteneur GPU démarre pendant le dépôt des photos et sert ensuite
  le calcul ; l'état rend `startup_s` (attente du lancement au calcul, conteneur prêt avant ou non).
  Image construite **dans le build** depuis `cuda_base` (COLMAP 4 avec ONNX Runtime, modèles ONNX
  téléchargés et vérifiés par sha256 dans `/root/.cache/colmap`, OpenMVS), volume monté sur `/work`
  (`reload()` au début, `commit()` avant l'état `done`). Sans `bench`, commandes de
  `run_reconstruction` d'atelier-3d (SIFT sur GPU, exhaustif, incrémental) ; `bench` (banc d'essai
  seulement, liste fermée `BENCH`) choisit points, appariement, cartographe et densification. Modèle
  SfM retenu = le plus fourni, converti en TXT (`cameras.txt`, `images.txt`).
- **Noms** : entrées `^[A-Za-z0-9_.-]{1,80}\.(jpg|jpeg|png)$` (contenu vérifié : signature JPEG/PNG
  conforme au `Content-Type`) ; sorties sur liste fermée. Seuls ces noms sont copiés, dans les deux
  sens ; un lien symbolique est ignoré.
- **Calcul mort** (délai de 2 h, conteneur perdu) : constaté à la lecture de l'état
  (`FunctionCall.get(timeout=0)`), le travail passe en `failed` (`"<étape> a échoué\n<raison>"`).
- **Annulation** (`DELETE`, ménage des travaux de plus de 24 h) : `cancel(terminate_containers=True)`,
  puis attente bornée à 60 s que l'appel ne soit plus en cours, puis suppression des fichiers et de
  l'état ; `reconstruct` relit l'état avant chaque écriture et s'arrête s'il a disparu.

## Essais

`python3 -m unittest discover -s modal/runner/tests -t modal` (bibliothèque standard, faux `modal`
en tête du `PATH`, aucun appel réel à Modal). Les essais de l'API `recon3d` demandent FastAPI et
httpx ; sans eux ils sont sautés. Pour les jouer, dans un conteneur jetable :
```
docker run --rm -v "$PWD/modal:/m:ro" -w /m -e PYTHONDONTWRITEBYTECODE=1 python:3.12-slim sh -c \
  'pip install -q fastapi==0.115.6 uvicorn==0.34.0 httpx==0.28.1 && python -m unittest discover -s runner/tests -t .'
```
