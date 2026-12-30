"""`GET /api/ai/<app>/runtime` : état du modèle chez le fournisseur (exécuteur simulé)."""
from __future__ import annotations

from datetime import timedelta

from django.utils import timezone

from api.models import Activation, UserCredential

from .base import MEMBRE, token
from .test_ia import IaTestCase, svc

URL = '/api/ai/craft-lab/runtime'
DEMARRE = {'state': 'starting', 'phase': 'load', 'since': '2026-12-30T16:48:10+00:00', 'error': None}
REPOS = {'state': 'stopped', 'phase': None, 'since': None, 'error': None}


class RuntimeTests(IaTestCase):

    def setUp(self):
        super().setUp()
        self.ex.results['runtime'] = ('succeeded', {'services': {'chat': DEMARRE, 'image': REPOS}}, None)

    def _posts(self):
        return [p for p in self.ex.posts if p['op'] == 'runtime']

    def _vieillit(self):
        Activation.objects.update(runtime_at=timezone.now() - timedelta(minutes=1))

    def test_premier_appel_lance_puis_rend(self):
        avant = self.pret().updated_at
        r = self.get(URL, self.alice_craft)
        self.assertEqual((r.status_code, r['Cache-Control']), (200, 'no-store'))
        self.assertEqual(r.json(), {'app': 'craft-lab', 'provider': 'modal', 'services': None, 'error_code': None,
                                    'checked_at': None, 'refreshing': True})
        corps = self.get(URL, self.alice_craft).json()
        self.assertEqual(corps['services'], {'chat': DEMARRE, 'image': REPOS})
        self.assertFalse(corps['refreshing'])
        self.assertEqual(self._posts()[0]['environment'], 'lab-craft-lab')
        # Le suivi de l'activation n'est pas touché par un relevé.
        self.assertEqual(Activation.objects.get().updated_at, avant)

    def test_releve_recent_rendu_sans_nouveau_job(self):
        self.pret()
        for _ in range(4):
            self.get(URL, self.alice_craft)
        self.assertEqual(len(self._posts()), 1)
        self._vieillit()
        corps = self.get(URL, self.alice_craft).json()
        self.assertTrue(corps['refreshing'])
        self.assertEqual(corps['services']['chat'], DEMARRE)     # l'ancien relevé reste affiché
        self.assertEqual(len(self._posts()), 2)

    def test_un_seul_job_a_la_fois(self):
        self.pret()
        self.ex.hold.add('runtime')
        for _ in range(3):
            self.assertTrue(self.get(URL, self.alice_craft).json()['refreshing'])
        self.assertEqual(len(self._posts()), 1)

    def test_valeurs_inconnues_ecartees(self):
        self.pret()
        self.ex.results['runtime'] = ('succeeded', {'services': {
            'chat': {'state': '<b>', 'phase': 'x', 'since': 12, 'error': 'trace brute'}, 'intrus': DEMARRE}}, None)
        self.get(URL, self.alice_craft)
        self.assertEqual(self.get(URL, self.alice_craft).json()['services'], {
            n: {'state': 'unknown', 'phase': None, 'since': None, 'error': None} for n in ('chat', 'image')})

    def test_echecs(self):
        self.pret()
        self.ex.results['runtime'] = ('failed', None, 'credential_refused')
        self.get(URL, self.alice_craft)
        corps = self.get(URL, self.alice_craft).json()
        self.assertEqual((corps['services'], corps['error_code']), (None, 'credential_refused'))
        self._vieillit()
        self.ex.down = True
        self.assertEqual(self.get(URL, self.alice_craft).json()['error_code'], 'runner_unavailable')

    def test_job_oublie_par_l_executeur(self):
        self.pret()
        self.get(URL, self.alice_craft)
        self.ex.jobs.clear()
        corps = self.get(URL, self.alice_craft).json()
        self.assertEqual((corps['error_code'], corps['refreshing']), ('runner_unavailable', False))

    def test_non_activee_ou_sans_jeton(self):
        self.pret()
        r = self.get(URL, self.bob_craft)
        self.assertEqual((r.status_code, r.json()['code'], r.json()['state']), (409, 'not_ready', None))
        UserCredential.objects.all().delete()
        r = self.get(URL, self.alice_craft)
        self.assertEqual((r.status_code, r.json()['code']), (409, 'not_configured'))
        self.assertEqual(self._posts(), [])

    def test_qui_peut_lire(self):
        self.pret()
        self.assertEqual(self.get(URL, self.alice).status_code, 200)           # interface d'oauth-hub
        for tok in (token('alice', MEMBRE, azp='code-route'), svc('craft-lab-admin')):
            self.assertEqual(self.get(URL, tok).status_code, 403)

    def test_aucun_secret(self):
        self.pret()
        self.get(URL, self.alice_craft)
        texte = self.get(URL, self.alice_craft).content.decode()
        for motif in ('ak-', 'as-', 'wk-', 'ws-', 'modal.run'):
            self.assertNotIn(motif, texte)
