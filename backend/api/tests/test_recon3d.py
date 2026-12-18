"""Sorte `recon3d` (contrat atelier-3d-modal v1, I1 et I4) côté backend : chargement du catalogue,
définition d'une app, liste « Mes IA », construction. L'exécuteur reste simulé (`FauxExecuteur`)."""
from __future__ import annotations

import copy
import json
import os
import tempfile
from pathlib import Path

from django.test import override_settings

from api import catalogue
from api.models import AppDefinition

from .test_ia import AI_APPS, CATALOGUE, EXEC, RUNNER_KEY, IaTestCase

RECON = {
    'kind': 'recon3d',
    'gpu': 'L4',
    'cuda_base': 'nvidia/cuda:12.8.1-cudnn-devel-ubuntu24.04@sha256:'
                 '24c8e3581ea6330038b0d374920721983312627f8adbfcf390bdb4b399d280ed',
    'colmap': '4.2.1',
    'openmvs': 'v2.4.0',
    'license': 'bsd-3-clause (COLMAP, ALIKED), apache-2.0 (LightGlue), agpl-3.0 (OpenMVS)',
    'label': 'Reconstruction photo → maillage texturé (COLMAP 4 + OpenMVS, GPU L4)',
}
# I4 : définition d'atelier-3d.
DEF_ATELIER = {'version': 1, 'provider': 'modal', 'title': 'Atelier 3D',
               'services': [{'name': 'recon3d', 'kind': 'recon3d', 'model': 'colmap4-aliked40-openmvs-cu128-l4'}]}

# Entrées hors forme (cas négatifs d'I1) : chacune doit être écartée au chargement.
MAUVAISES = {
    'recon-champ-en-trop': {**RECON, 'hf_repo': 'o/m'},
    'recon-size-b': {**RECON, 'size_b': 1},
    'recon-revision': {**RECON, 'revision': '0' * 40},
    'recon-sans-empreinte': {**RECON, 'cuda_base': 'nvidia/cuda:12.6.3-devel-ubuntu24.04'},
    'recon-autre-registre': {**RECON, 'cuda_base': 'evil/cuda:1@sha256:' + '0' * 64},
    'recon-cpu': {**RECON, 'gpu': 'cpu'},
    'recon-colmap': {**RECON, 'colmap': '3.11'},
    'recon-openmvs': {**RECON, 'openmvs': '2.3.0'},
    'recon-sans-label': {k: v for k, v in RECON.items() if k != 'label'},
}


class Recon3dTests(IaTestCase):
    def setUp(self) -> None:
        super().setUp()
        data = copy.deepcopy(CATALOGUE)
        data['models']['colmap4-aliked40-openmvs-cu128-l4'] = RECON
        data['models'].update(MAUVAISES)
        tmp = tempfile.NamedTemporaryFile('w', suffix='.json', delete=False)
        json.dump(data, tmp)
        tmp.close()
        self.addCleanup(os.unlink, tmp.name)
        cfg = override_settings(OAUTH_HUB_RUNNERS={'modal': {
            'url': EXEC, 'catalogue': tmp.name, 'cap_usd': 28.0, 'credit_usd': 30.0}})
        cfg.enable()
        self.addCleanup(cfg.disable)
        self.assertEqual(RUNNER_KEY, 'k' * 40)
        self.assertIn('craft-lab-admin', AI_APPS)

    def test_chargement_garde_l_entree_conforme_et_ecarte_les_autres(self):
        models = catalogue.load('modal')
        self.assertEqual(models['colmap4-aliked40-openmvs-cu128-l4'], RECON)
        for mid in MAUVAISES:
            self.assertNotIn(mid, models)
        # Les sortes existantes sont chargées comme avant (le catalogue de test n'est pas strict).
        for mid in CATALOGUE['models']:
            self.assertEqual(models[mid], CATALOGUE['models'][mid])

    def test_vrai_catalogue_du_depot(self):
        path = Path(__file__).resolve().parents[3] / 'modal' / 'catalogue.json'
        if not path.exists():   # backend seul monté (essai.sh) : rien à relire
            self.skipTest('modal/catalogue.json absent du montage')
        raw = json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual(raw['models']['colmap4-aliked40-openmvs-cu128-l4'], RECON)
        self.assertTrue(catalogue.recon3d_entry_ok(raw['models']['colmap4-aliked40-openmvs-cu128-l4']))

    def test_definition_i4_acceptee(self):
        resp = self.definit(body=DEF_ATELIER)
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(AppDefinition.objects.get().definition, DEF_ATELIER)
        ligne = self.get('/api/ai/', self.alice).json()[0]
        self.assertEqual(ligne['services'], [{'name': 'recon3d', 'kind': 'recon3d',
                                              'model': 'colmap4-aliked40-openmvs-cu128-l4', 'gpu': 'L4'}])
        self.assertEqual(ligne['title'], 'Atelier 3D')

    def test_definition_vers_entree_hors_forme_refusee(self):
        for mid in MAUVAISES:
            with self.subTest(model=mid):
                body = {**DEF_ATELIER, 'services': [{'name': 'recon3d', 'kind': 'recon3d', 'model': mid}]}
                resp = self.definit(body=body)
                self.assertEqual(resp.status_code, 400, resp.content)
                self.assertEqual(resp.json()['field'], 'services[0].model')
        self.assertFalse(AppDefinition.objects.exists())

    def test_sorte_differente_du_catalogue_refusee(self):
        for kind, model in (('chat', 'colmap4-aliked40-openmvs-cu128-l4'), ('recon3d', 'petit-chat')):
            with self.subTest(kind=kind, model=model):
                body = {**DEF_ATELIER, 'services': [{'name': 'recon3d', 'kind': kind, 'model': model}]}
                resp = self.definit(body=body)
                self.assertEqual((resp.status_code, resp.json()['field']), (400, 'services[0].kind'))

    def test_construction_transmet_la_definition(self):
        self.depose()
        self.assertEqual(self.definit(body=DEF_ATELIER).status_code, 200)
        resp = self.active()
        self.assertEqual(resp.status_code, 202, resp.content)
        builds = [p for p in self.ex.posts if p.get('op') == 'build']
        self.assertEqual(len(builds), 1)
        self.assertEqual(builds[0]['definition'], DEF_ATELIER)
        self.assertEqual(builds[0]['environment'], 'lab-craft-lab')
