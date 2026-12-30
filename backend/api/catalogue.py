"""Catalogue fermé des modèles d'un exécuteur, et validation d'une définition d'app (I1.4).

Le catalogue (`oauth-hub/modal/catalogue.json`) est la propriété du lab : copié dans l'image du
backend et dans celle de l'exécuteur. Une app ne choisit que des **identifiants** du catalogue et
des **noms** de services — aucun code, aucune image, aucun GPU libre. L'exécuteur revalide la même
définition (défense en profondeur, `modal/runner/catalogue.py`).

Le catalogue est relu à chaque appel : quelques centaines d'octets, et aucun état périmé possible
après un redéploiement de l'image.
"""
from __future__ import annotations

import hashlib
import json
import re

from django.conf import settings

SERVICE_RE = re.compile(r'^[a-z][a-z0-9-]{0,30}$')
KINDS = ('chat', 'ocr', 'image', 'recon3d')
# Sorte `recon3d` (contrat atelier-3d-modal v1, I1) : validée ici comme dans l'exécuteur
# (`modal/runner/catalogue.py`). Une entrée hors forme est écartée au chargement : aucune définition
# ne peut la choisir (« Modèle hors catalogue »). Les autres sortes sont chargées comme avant.
RECON3D_FIELDS = {'kind', 'gpu', 'cuda_base', 'colmap', 'openmvs', 'license', 'label'}
RECON3D_FORMS = {
    'cuda_base': re.compile(r'^nvidia/cuda:[0-9][0-9a-z.-]*@sha256:[0-9a-f]{64}$'),
    'colmap': re.compile(r'^[0-9]+\.[0-9]+\.[0-9]+$'),
    'openmvs': re.compile(r'^v[0-9]+\.[0-9]+\.[0-9]+$'),
}
TITLE_MAX = 60
# Nom lisible de l'app (I1.4 v7) : affiché par l'interface, jamais interprété. `<`, `>` et les
# caractères de contrôle sont refusés (défense en profondeur : Angular échappe déjà tout).
TITLE_FORBIDDEN = re.compile(r'[<>\x00-\x1f\x7f]')


class InvalidDefinition(Exception):
    def __init__(self, field: str, detail: str) -> None:
        super().__init__(field)
        self.field = field
        self.detail = detail


def recon3d_entry_ok(entry) -> bool:
    """Entrée `recon3d` conforme à I1 : exactement ses champs, GPU L4, formes épinglées."""
    if not isinstance(entry, dict) or set(entry) != RECON3D_FIELDS or entry.get('kind') != 'recon3d':
        return False
    if entry['gpu'] != 'L4':
        return False
    for field, rx in RECON3D_FORMS.items():
        if not isinstance(entry[field], str) or not rx.match(entry[field]):
            return False
    return all(isinstance(entry[f], str) and entry[f].strip() and len(entry[f]) <= limit
               for f, limit in (('license', 80), ('label', 200)))


def load(runner: str) -> dict:
    """Les modèles du catalogue de cet exécuteur ; `{}` si illisible (rien n'est alors accepté)."""
    conf = settings.OAUTH_HUB_RUNNERS.get(runner) or {}
    path = conf.get('catalogue')
    if not path:
        return {}
    try:
        with open(path, encoding='utf-8') as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    models = data.get('models') if isinstance(data, dict) else None
    if not isinstance(models, dict):
        return {}
    return {mid: m for mid, m in models.items()
            if not (isinstance(m, dict) and m.get('kind') == 'recon3d') or recon3d_entry_ok(m)}


def canonical(definition: dict) -> str:
    return json.dumps(definition, sort_keys=True, separators=(',', ':'), ensure_ascii=False)


def deployable(definition: dict) -> dict:
    """La partie d'une définition qui décide d'un déploiement : ni `title` (I1.4 v7), ni
    `alternatives` (fournisseurs relayés : rien n'est construit pour eux)."""
    return {k: v for k, v in definition.items() if k not in ('title', 'alternatives')}


def sha256(definition: dict) -> str:
    """Empreinte de ce qui est déployé. `title` n'y entre pas : renommer une app ne rend pas ses
    activations `outdated` (aucun redéploiement à payer pour un libellé), et une définition v6
    garde exactement la même empreinte quand l'app ajoute `title`."""
    return hashlib.sha256(canonical(deployable(definition)).encode()).hexdigest()


def validate(body, provider_slugs: set[str], models_for, relay_slugs: set[str] = frozenset()) -> dict:
    """Valide le contenu de `lab-ai.json`. Rend la définition normalisée.

    `provider_slugs` : fournisseurs « clés fixes » actifs ; `models_for(slug)` : modèles du
    catalogue de l'exécuteur de ce fournisseur ; `relay_slugs` : fournisseurs relayés, admis dans
    `alternatives`. Lève InvalidDefinition(field, detail).
    """
    if not isinstance(body, dict):
        raise InvalidDefinition('body', "La définition doit être un objet JSON.")
    unknown = set(body) - {'version', 'provider', 'title', 'services', 'alternatives'}
    if unknown:
        raise InvalidDefinition(sorted(unknown)[0], "Champ inconnu.")
    title = None
    if 'title' in body:
        title = body['title']
        if not isinstance(title, str) or not title.strip() or len(title.strip()) > TITLE_MAX \
                or TITLE_FORBIDDEN.search(title):
            raise InvalidDefinition(
                'title', f"Nom lisible de 1 à {TITLE_MAX} caractères, sans < ni >.")
        title = title.strip()
    version = body.get('version')
    if version != 1 or isinstance(version, bool):
        raise InvalidDefinition('version', "Seule la version 1 est prise en charge.")
    provider = body.get('provider')
    if not isinstance(provider, str) or provider not in provider_slugs:
        raise InvalidDefinition('provider', "Fournisseur inconnu ou inactif.")
    services = body.get('services')
    if not isinstance(services, list) or not 1 <= len(services) <= 3:
        raise InvalidDefinition('services', "De 1 à 3 services.")
    models = models_for(provider)
    seen: set[str] = set()
    out = []
    for i, svc in enumerate(services):
        where = f'services[{i}]'
        if not isinstance(svc, dict):
            raise InvalidDefinition(where, "Un service doit être un objet.")
        unknown = set(svc) - {'name', 'kind', 'model'}
        if unknown:
            raise InvalidDefinition(f'{where}.{sorted(unknown)[0]}', "Champ inconnu.")
        name, kind, model = svc.get('name'), svc.get('kind'), svc.get('model')
        if not isinstance(name, str) or not SERVICE_RE.match(name):
            raise InvalidDefinition(f'{where}.name', "Nom de service invalide.")
        if name in seen:
            raise InvalidDefinition(f'{where}.name', "Nom de service en double.")
        seen.add(name)
        if kind not in KINDS:
            raise InvalidDefinition(f'{where}.kind', "Type inconnu (chat, ocr, image ou recon3d).")
        entry = models.get(model) if isinstance(model, str) else None
        if not isinstance(entry, dict):
            raise InvalidDefinition(f'{where}.model', "Modèle hors catalogue.")
        if entry.get('kind') != kind:
            raise InvalidDefinition(f'{where}.kind', "Ce modèle n'est pas de ce type.")
        out.append({'name': name, 'kind': kind, 'model': model})
    normalized = {'version': 1, 'provider': provider, 'services': out}
    if title is not None:
        normalized['title'] = title
    if 'alternatives' in body:
        alternatives = body['alternatives']
        if not isinstance(alternatives, list) or not alternatives \
                or not all(isinstance(a, str) and a in relay_slugs for a in alternatives) \
                or len(set(alternatives)) != len(alternatives):
            raise InvalidDefinition('alternatives', "Fournisseurs inconnus, inactifs ou en double.")
        if any(s['kind'] != 'chat' for s in out):
            raise InvalidDefinition('alternatives', "Réservé aux apps dont tous les services sont « chat ».")
        normalized['alternatives'] = alternatives
    return normalized
