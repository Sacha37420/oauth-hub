"""IA par fournisseur « clés fixes » (chantier modal-ia, contrat I1.1 à I1.5, v6).

Ce qui est RÉEL : authentification, permissions, vues, chiffrement, base, client de l'exécuteur
(`api.runner`). Ce qui est SIMULÉ : l'exécuteur `oauth-hub-modal` lui-même (ses réponses HTTP),
par `FauxExecuteur` — jamais aucun appel à Modal.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest import mock

from django.apps import apps as django_apps
from django.test import override_settings
from django.utils import timezone

from api.models import Activation, AppDefinition, KeyHandoff, Provider, TrustedClient, UserCredential

from .base import CLIENTS_DU_REALM, HUB, MEMBRE, HubTestCase, colonnes_brutes, reponse, token

TOKEN_ID = 'ak-JetonDeCompte0123456789'
TOKEN_SECRET = 'as-SecretDeCompte0123456789abcdef'
KEY_ID = 'wk-CleProxy0001'
KEY_SECRET = 'ws-SecretProxy0001abcdef'
RUNNER_KEY = 'k' * 40
EXEC = 'http://oauth-hub-modal:8080'

CATALOGUE = {'version': 1, 'models': {
    'petit-chat': {'kind': 'chat', 'gpu': 'L4', 'hf_repo': 'o/m', 'revision': '0' * 40,
                   'size_b': 4, 'license': 'x', 'label': 'x', 'tool_call_parser': 'hermes',
                   'max_model_len': 4096},
    'code-chat': {'kind': 'chat', 'gpu': 'L4', 'hf_repo': 'o/c', 'revision': '1' * 40,
                  'size_b': 7, 'license': 'x', 'label': 'x', 'tool_call_parser': 'hermes',
                  'max_model_len': 4096},
    'dessin': {'kind': 'image', 'gpu': 'cpu', 'hf_repo': 'o/i', 'revision': '2' * 40,
               'size_b': 3, 'license': 'x', 'label': 'x'},
}}

AI_APPS = {
    'craft-lab-admin': {'app': 'craft-lab', 'frontend_client': 'craft-lab'},
    'lab-admin-admin': {'app': 'lab-workspace', 'frontend_client': 'lab-admin'},
    'code-route-admin': {'app': 'code-route', 'frontend_client': 'code-route'},
}

DEF_CRAFT = {'version': 1, 'provider': 'modal', 'services': [
    {'name': 'chat', 'kind': 'chat', 'model': 'petit-chat'},
    {'name': 'image', 'kind': 'image', 'model': 'dessin'},
]}
DEF_WS = {'version': 1, 'provider': 'modal', 'services': [
    {'name': 'chat', 'kind': 'chat', 'model': 'code-chat'}]}
ENDPOINTS = {'chat': 'https://alice--chat-server.modal.run',
             'image': 'https://alice--image-server.modal.run'}


def svc(client: str) -> str:
    """Jeton client_credentials d'un compte de service : ni email ni groupes."""
    return token(f'service-account-{client}', groups=None, azp=client, email=None)


class FauxExecuteur:
    """L'API HTTP de l'exécuteur (modal/README.md), en mémoire.

    `results[op]` : (état final, result, error_code) ; `hold` : ops qui restent `running` tant
    qu'on ne les libère pas. `posts` garde chaque corps de `POST /jobs` reçu.
    """

    def __init__(self) -> None:
        self.jobs: dict[str, dict] = {}
        self.posts: list[dict] = []
        self.hold: set[str] = set()
        self.queue_full = False
        self.down = False
        self.results = {
            'check': ('succeeded', {}, None),
            'billing': ('succeeded', {'cost_month_usd': 3.5}, None),
            'build': ('succeeded', {'endpoints': dict(ENDPOINTS), 'key_id': KEY_ID,
                                    'key_secret': KEY_SECRET}, None),
            'rotate': ('succeeded', {'key_id': 'wk-CleProxy0002', 'key_secret': 'ws-SecretProxy0002'}, None),
            'destroy': ('succeeded', {}, None),
        }

    def _auth(self, headers):
        assert headers.get('X-Runner-Key') == RUNNER_KEY, 'clé de l’exécuteur absente'

    def post(self, url, json=None, headers=None, timeout=None):
        import requests
        if self.down:
            raise requests.ConnectionError(f'connexion refusée vers {url}')
        self._auth(headers or {})
        assert url == f'{EXEC}/jobs', url
        if self.queue_full:
            return reponse(429, {'code': 'queue_full'})
        self.posts.append(json)
        job_id = f'{len(self.posts):032x}'
        self.jobs[job_id] = {'op': json['op'], 'state': 'queued', 'payload': json}
        return reponse(202, {'job_id': job_id})

    def _view(self, job_id):
        job = self.jobs[job_id]
        if job['state'] in ('queued', 'running') and job['op'] not in self.hold:
            state, result, code = self.results[job['op']]
            if job['op'] == 'build' and result and result.get('endpoints') == ENDPOINTS:
                # Une URL par service DÉCLARÉ dans la définition reçue.
                names = [s['name'] for s in job['payload']['definition']['services']]
                result = {**result, 'endpoints': {n: ENDPOINTS.get(n, f'https://alice--{n}.modal.run')
                                                  for n in names}}
            job.update(state=state, result=result if state == 'succeeded' else None, error_code=code)
        elif job['op'] in self.hold:
            job['state'] = 'running'
        return {'job_id': job_id, 'op': job['op'], 'state': job['state'], 'step': 'deploy:chat',
                'result': job.get('result'), 'error_code': job.get('error_code')}

    def get(self, url, headers=None, timeout=None):
        import requests
        if self.down:
            raise requests.ConnectionError('injoignable')
        self._auth(headers or {})
        job_id = url.rsplit('/', 1)[1]
        if job_id not in self.jobs:
            return reponse(404, {'code': 'not_found'})
        return reponse(200, self._view(job_id))

    def delete(self, url, headers=None, timeout=None):
        self.jobs.pop(url.rsplit('/', 1)[1], None)
        return reponse(204, {})

    def release(self, op):
        self.hold.discard(op)


class IaTestCase(HubTestCase):

    def setUp(self) -> None:
        super().setUp()
        tmp = tempfile.NamedTemporaryFile('w', suffix='.json', delete=False)
        json.dump(CATALOGUE, tmp)
        tmp.close()
        self.addCleanup(os.unlink, tmp.name)
        cfg = override_settings(
            OAUTH_HUB_AI_APPS=AI_APPS,
            OAUTH_HUB_RUNNER_KEY=RUNNER_KEY,
            OAUTH_HUB_RUNNERS={'modal': {'url': EXEC, 'catalogue': tmp.name,
                                         'cap_usd': 28.0, 'credit_usd': 30.0}},
        )
        cfg.enable()
        self.addCleanup(cfg.disable)
        self.ex = FauxExecuteur()
        for verb in ('post', 'get', 'delete'):
            self._patch(f'api.runner.requests.{verb}', side_effect=getattr(self.ex, verb))
        self._patch('api.runner.time.sleep')
        # Graine réelle de la migration 0005 (la base de test l'a jouée ; setUp l'a vidée).
        from importlib import import_module
        import_module('api.migrations.0005_seed_modal').seed(django_apps, None)
        self.modal = Provider.objects.get(kind=Provider.KIND_STATIC_KEYS)
        self.alice = token('alice', MEMBRE)                     # interface d'oauth-hub
        self.alice_craft = token('alice', MEMBRE, azp='craft-lab')
        self.bob_craft = token('bob', MEMBRE, azp='craft-lab')

    # ── Raccourcis ────────────────────────────────────────────────────────────
    def depose(self, tok=None):
        return self.call('put', '/api/keys/modal/credential/', tok or self.alice,
                         {'token_id': TOKEN_ID, 'token_secret': TOKEN_SECRET, 'label': 'perso'})

    def definit(self, client='craft-lab-admin', app='craft-lab', body=DEF_CRAFT):
        return self.call('put', f'/api/ai/apps/{app}/', svc(client), body)

    def active(self, tok=None, app='craft-lab'):
        return self.call('post', f'/api/ai/{app}/activate', tok or self.alice)

    def pret(self, tok=None, app='craft-lab', client='craft-lab-admin', body=DEF_CRAFT):
        """Clé déposée, définition enregistrée, IA activée et construite."""
        tok = tok or self.alice
        if not UserCredential.objects.filter(owner_sub=f"sub-{self._uid(tok)}").exists():
            self.assertEqual(self.depose(tok).status_code, 200)
        if not AppDefinition.objects.filter(app=app).exists():
            self.assertEqual(self.definit(client, app, body).status_code, 200)
        resp = self.active(tok, app)
        self.assertIn(resp.status_code, (200, 202), resp.content)
        self.get('/api/ai/', tok)  # lecture ⇒ suivi du job
        return Activation.objects.get(app=app, owner_sub=f'sub-{self._uid(tok)}')

    @staticmethod
    def _uid(tok):
        import jwt
        return jwt.decode(tok, options={'verify_signature': False})['preferred_username']

    def cle(self, tok, app='craft-lab', body=None):
        return self.call('post', f'/api/ai/{app}/key', tok, body)


# ══════════════════════════════════════════════════════════════════════════════

class GraineEtGenericiteTests(IaTestCase):

    def test_graine_modal(self):
        p = self.modal
        self.assertEqual((p.slug, p.kind, p.credential_fields, p.auth_scheme, p.runner),
                         ('modal', 'static_keys', ['token_id', 'token_secret'], 'modal-proxy', 'modal'))
        self.assertEqual(p.endpoint_host_suffixes, ['.modal.run', '.modal.direct'])
        self.assertTrue(p.enabled)
        self.assertFalse(p.is_configured)  # jamais connectable par les routes OAuth2

    def test_aucune_branche_sur_le_slug(self):
        src = Path(__file__).resolve().parent.parent
        for name in ('views_ai.py', 'views.py', 'runner.py', 'catalogue.py', 'authentication.py',
                     'models.py', 'permissions.py', 'serializers.py'):
            with self.subTest(fichier=name):
                code = (src / name).read_text()
                self.assertNotRegex(code, r"""==\s*['"]modal['"]|['"]modal['"]\s*==""")

    def test_un_autre_fournisseur_static_keys_suit_le_meme_code(self):
        """Renommer la ligne suffit : rien ne dépend du slug."""
        self.modal.delete()
        Provider.objects.create(slug='nuage', display_name='Nuage', kind='static_keys',
                                credential_fields=['token_id', 'token_secret'],
                                auth_scheme='modal-proxy', runner='modal',
                                endpoint_host_suffixes=['.modal.run'])
        resp = self.call('put', '/api/keys/nuage/credential/', self.alice,
                         {'token_id': TOKEN_ID, 'token_secret': TOKEN_SECRET})
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(self.get('/api/keys/', self.alice).json()[0]['provider'], 'nuage')

    def test_routes_oauth2_refusent_un_fournisseur_static_keys(self):
        for path in ('/api/providers/modal/authorize/', '/api/providers/modal/token/',
                     '/api/providers/modal/status/'):
            with self.subTest(path=path):
                self.assertEqual(self.get(path, self.alice).status_code, 404)

    def test_un_fournisseur_static_keys_ne_se_modifie_pas_par_l_api(self):
        dev = token('dan', ['developers'])
        resp = self.call('patch', '/api/providers/modal/', dev, {'runner': 'autre', 'token_url': 'https://x.example/t'})
        self.assertEqual(resp.status_code, 400)
        self.modal.refresh_from_db()
        self.assertEqual(self.modal.runner, 'modal')
        self.assertEqual(self.call('patch', '/api/providers/modal/', dev, {'enabled': False}).status_code, 200)

    def test_un_site_oauth2_exige_toujours_ses_urls(self):
        dev = token('dan', ['developers'])
        resp = self.call('post', '/api/providers/', dev, {
            'slug': 'sans-url', 'display_name': 'X', 'client_id': 'c', 'client_secret': 's'})
        self.assertEqual(resp.status_code, 400)
        self.assertIn('authorization_url', resp.json())

    def test_chemins_exacts_sans_redirection(self):
        self.pret()
        for method, path, tok in (
                ('get', '/api/keys/', self.alice), ('get', '/api/ai/', self.alice),
                ('post', '/api/ai/craft-lab/key', self.alice_craft),
                ('post', '/api/ai/craft-lab/rotate', self.alice_craft),
                ('get', '/api/ai/craft-lab/job', self.alice)):
            with self.subTest(path=path):
                resp = self.call(method, path, tok)
                self.assertNotIn(resp.status_code, (301, 302, 308))
                self.assertLess(resp.status_code, 300, resp.content)


class MesClesTests(IaTestCase):

    def test_liste_vide_sans_fournisseur_static_keys(self):
        self.modal.delete()
        self.assertEqual(self.get('/api/keys/', self.alice).json(), [])

    def test_forme_de_get_keys(self):
        data = self.get('/api/keys/', self.alice).json()
        self.assertEqual(data, [{
            'provider': 'modal', 'display_name': 'Modal',
            'credential_fields': ['token_id', 'token_secret'],
            'credential': {'configured': False, 'label': '', 'updated_at': None},
            'cost_month_usd': None, 'cost_at': None, 'cap_usd': 28.0, 'credit_usd': 30.0,
        }])

    def test_depot_verifie_puis_chiffre(self):
        resp = self.depose()
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(resp['Cache-Control'], 'no-store')
        body = resp.json()
        self.assertEqual(set(body), {'provider', 'configured', 'label', 'updated_at'})
        self.assertEqual((body['provider'], body['configured'], body['label']), ('modal', True, 'perso'))
        # Vérifié chez le fournisseur, jeton transmis dans le corps (jamais ailleurs).
        self.assertEqual(self.ex.posts[0], {'op': 'check', 'token': {
            'token_id': TOKEN_ID, 'token_secret': TOKEN_SECRET}})
        brut = colonnes_brutes('user_credentials')
        self.assertNotIn(TOKEN_ID, brut)
        self.assertNotIn(TOKEN_SECRET, brut)
        cred = UserCredential.objects.get()
        self.assertEqual(cred.secret, {'token_id': TOKEN_ID, 'token_secret': TOKEN_SECRET})
        self.assertEqual((cred.owner_sub, cred.owner_uid), ('sub-alice', 'alice'))
        self.assertEqual(KeyHandoff.objects.get().kind, 'credential_put')

    def test_jeton_refuse_par_modal_rien_n_est_enregistre(self):
        self.ex.results['check'] = ('failed', None, 'credential_refused')
        resp = self.depose()
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json(), {'detail': 'Modal refuse ce jeton.', 'code': 'credential_refused'})
        self.assertFalse(UserCredential.objects.exists())
        self.assertNotIn(TOKEN_SECRET, colonnes_brutes('key_handoffs'))

    def test_jeton_refuse_ne_remplace_pas_l_ancien(self):
        self.depose()
        self.ex.results['check'] = ('failed', None, 'credential_refused')
        self.call('put', '/api/keys/modal/credential/', self.alice,
                  {'token_id': 'ak-Autre', 'token_secret': 'as-Autre'})
        self.assertEqual(UserCredential.objects.get().secret['token_id'], TOKEN_ID)

    def test_depot_invalide(self):
        cas = [
            ({'token_id': TOKEN_ID}, 'token_secret'),
            ({'token_id': TOKEN_ID, 'token_secret': ''}, 'token_secret'),
            ({'token_id': '  ', 'token_secret': TOKEN_SECRET}, 'token_id'),
            ({'token_id': TOKEN_ID, 'token_secret': 'x' * 513}, 'token_secret'),
            ({'token_id': TOKEN_ID, 'token_secret': 5}, 'token_secret'),
            ({'token_id': TOKEN_ID, 'token_secret': TOKEN_SECRET, 'pirate': '1'}, 'pirate'),
        ]
        for body, field in cas:
            with self.subTest(field=field):
                resp = self.call('put', '/api/keys/modal/credential/', self.alice, body)
                self.assertEqual(resp.status_code, 400)
                self.assertEqual((resp.json()['code'], resp.json()['field']), ('invalid', field))
        self.assertEqual(self.ex.posts, [])

    def test_fournisseur_inconnu_404(self):
        resp = self.call('put', '/api/keys/rien/credential/', self.alice, {'token_id': 'a'})
        self.assertEqual((resp.status_code, resp.json()['code']), (404, 'not_found'))

    def test_ecriture_depuis_une_autre_app_refusee(self):
        TrustedClient.objects.create(client_id='lab-admin')
        resp = self.depose(token('alice', MEMBRE, azp='lab-admin'))
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(self.depose(self.alice_craft).status_code, 403)
        self.assertFalse(UserCredential.objects.exists())

    def test_executeur_indisponible_ou_file_pleine(self):
        self.ex.down = True
        resp = self.depose()
        self.assertEqual((resp.status_code, resp.json()['code']), (503, 'runner_unavailable'))
        self.assertNotIn('oauth-hub-modal', resp.content.decode())
        self.ex.down, self.ex.queue_full = False, True
        resp = self.depose()
        self.assertEqual((resp.status_code, resp.json()['code']), (429, 'queue_full'))
        self.assertFalse(UserCredential.objects.exists())

    def test_retrait_idempotent(self):
        self.depose()
        for _ in range(2):
            self.assertEqual(self.call('delete', '/api/keys/modal/credential/', self.alice).status_code, 204)
        self.assertFalse(UserCredential.objects.exists())

    def test_cles_par_utilisateur(self):
        self.depose()
        bob = self.get('/api/keys/', token('bob', MEMBRE)).json()[0]
        self.assertFalse(bob['credential']['configured'])

    def test_consommation_relevee_au_plus_une_fois_par_heure(self):
        self.depose()
        self.get('/api/keys/', self.alice)            # lance le relevé
        data = self.get('/api/keys/', self.alice).json()[0]  # lit son résultat
        self.assertEqual(data['cost_month_usd'], 3.5)
        self.assertIsNotNone(data['cost_at'])
        for _ in range(3):
            self.get('/api/keys/', self.alice)
        self.assertEqual([p['op'] for p in self.ex.posts], ['check', 'billing'])
        UserCredential.objects.update(cost_at=timezone.now() - timedelta(hours=2))
        self.get('/api/keys/', self.alice)
        self.assertEqual([p['op'] for p in self.ex.posts], ['check', 'billing', 'billing'])


class DefinitionTests(IaTestCase):

    def test_enregistrement_et_changed(self):
        resp = self.definit()
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        self.assertEqual(set(body), {'app', 'sha256', 'changed'})
        self.assertEqual((body['app'], body['changed']), ('craft-lab', True))
        self.assertRegex(body['sha256'], r'^[0-9a-f]{64}$')
        again = self.definit().json()
        self.assertEqual((again['sha256'], again['changed']), (body['sha256'], False))
        d = AppDefinition.objects.get()
        self.assertEqual((d.service_client, d.frontend_client), ('craft-lab-admin', 'craft-lab'))

    def test_changed_rend_les_activations_outdated_qui_servent_encore(self):
        self.pret()
        autre = {'version': 1, 'provider': 'modal', 'services': [
            {'name': 'chat', 'kind': 'chat', 'model': 'code-chat'},
            {'name': 'image', 'kind': 'image', 'model': 'dessin'}]}
        self.assertTrue(self.definit(body=autre).json()['changed'])
        act = Activation.objects.get()
        self.assertEqual(act.state, 'outdated')
        ligne = self.get('/api/ai/', self.alice).json()[0]
        self.assertTrue(ligne['activation']['outdated'])
        self.assertEqual(self.cle(self.alice_craft).status_code, 200)  # sert quand même
        # Redéployer depuis « Mes IA » : 202
        self.assertEqual(self.active().status_code, 202)

    def test_definitions_refusees(self):
        def svc_(name='chat', kind='chat', model='petit-chat', **extra):
            return {'name': name, 'kind': kind, 'model': model, **extra}
        cas = [
            ({**DEF_CRAFT, 'image': 'evil:latest'}, 'image'),
            ({**DEF_CRAFT, 'version': 2}, 'version'),
            ({**DEF_CRAFT, 'provider': 'github'}, 'provider'),
            ({**DEF_CRAFT, 'services': []}, 'services'),
            ({**DEF_CRAFT, 'services': [svc_(name=f's{i}') for i in range(4)]}, 'services'),
            ({**DEF_CRAFT, 'services': [svc_(model='llama-70b')]}, 'services[0].model'),
            ({**DEF_CRAFT, 'services': [svc_(kind='ocr')]}, 'services[0].kind'),
            ({**DEF_CRAFT, 'services': [svc_(kind='video')]}, 'services[0].kind'),
            ({**DEF_CRAFT, 'services': [svc_(gpu='H100')]}, 'services[0].gpu'),
            ({**DEF_CRAFT, 'services': [svc_(), svc_()]}, 'services[1].name'),
            ({**DEF_CRAFT, 'services': [svc_(name='Chat!')]}, 'services[0].name'),
            ('pas un objet', 'body'),
        ]
        for body, field in cas:
            with self.subTest(field=field):
                resp = self.definit(body=body)
                self.assertEqual(resp.status_code, 400, resp.content)
                self.assertEqual((resp.json()['code'], resp.json()['field']), ('invalid', field))
                self.assertIn('detail', resp.json())
        self.assertFalse(AppDefinition.objects.exists())

    def test_seul_le_compte_de_service_de_l_app(self):
        self.assertEqual(self.definit(client='code-route-admin', app='craft-lab').status_code, 403)
        for tok in (self.alice, self.alice_craft, token('dan', ['developers'])):
            resp = self.call('put', '/api/ai/apps/craft-lab/', tok, DEF_CRAFT)
            self.assertEqual((resp.status_code, resp.json()['code']), (403, 'forbidden'))
        self.assertFalse(AppDefinition.objects.exists())


class TitreV7Tests(IaTestCase):
    """Contrat I1.4 v7 : `title` facultatif (1 à 60 caractères, sans < ni >)."""

    def test_titre_accepte_conserve_et_rendu(self):
        resp = self.definit(body={**DEF_CRAFT, 'title': '  Craft Lab  '})
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(AppDefinition.objects.get().definition['title'], 'Craft Lab')
        ligne = self.get('/api/ai/', self.alice).json()[0]
        self.assertEqual((ligne['app'], ligne['title']), ('craft-lab', 'Craft Lab'))
        self.assertEqual(self.definit(body={**DEF_CRAFT, 'title': 'x' * 60}).status_code, 200)

    def test_absent_comportement_v6_repli_sur_app(self):
        self.assertEqual(self.definit().status_code, 200)
        self.assertNotIn('title', AppDefinition.objects.get().definition)
        ligne = self.get('/api/ai/', self.alice).json()[0]
        self.assertEqual(ligne['title'], 'craft-lab')

    def test_titres_refuses(self):
        for bad in ('', '   ', 'x' * 61, '<b>Craft</b>', 'a > b', 'deux\nlignes', 42, None, ['x']):
            with self.subTest(title=bad):
                resp = self.definit(body={**DEF_CRAFT, 'title': bad})
                self.assertEqual(resp.status_code, 400, resp.content)
                self.assertEqual((resp.json()['code'], resp.json()['field']), ('invalid', 'title'))
        self.assertFalse(AppDefinition.objects.exists())

    def test_titre_hors_empreinte_aucune_activation_perimee(self):
        """Ajouter ou changer le titre ne rend pas `outdated` : rien à redéployer pour un libellé."""
        sha_v6 = self.definit().json()['sha256']
        self.pret()
        resp = self.definit(body={**DEF_CRAFT, 'title': 'Craft Lab'}).json()
        self.assertEqual((resp['sha256'], resp['changed']), (sha_v6, False))
        resp = self.definit(body={**DEF_CRAFT, 'title': 'Craft Lab 2'}).json()
        self.assertEqual((resp['sha256'], resp['changed']), (sha_v6, False))
        self.assertEqual(Activation.objects.get().state, 'ready')
        ligne = self.get('/api/ai/', self.alice).json()[0]
        self.assertEqual(ligne['title'], 'Craft Lab 2')  # le titre, lui, est bien mis à jour
        self.assertFalse(ligne['activation']['outdated'])

    def test_titre_transmis_a_l_executeur(self):
        self.definit(body={**DEF_CRAFT, 'title': 'Craft Lab'})
        self.pret()
        build = [p for p in self.ex.posts if p['op'] == 'build'][-1]
        self.assertEqual(build['definition']['title'], 'Craft Lab')


class NotReadyPendantUnJobV71Tests(IaTestCase):
    """Contrat v7.1 : job en cours sur une activation ready/outdated ⇒ 409 not_ready, state building."""

    def test_cle_pendant_un_job_rend_building(self):
        for etat in ('ready', 'outdated'):
            with self.subTest(etat=etat):
                act = self.pret()
                Activation.objects.filter(pk=act.pk).update(state=etat, job_op='build', job_id='f' * 32)
                self.ex.jobs['f' * 32] = {'op': 'build', 'state': 'running', 'payload': {}}
                self.ex.hold.add('build')  # le job reste « en cours »
                for tok, body in ((self.alice_craft, None), (svc('craft-lab-admin'), {'on_behalf_of': 'sub-alice'})):
                    resp = self.cle(tok, body=body)
                    self.assertEqual(resp.status_code, 409, resp.content)
                    self.assertEqual((resp.json()['code'], resp.json()['state']), ('not_ready', 'building'))
                self.ex.hold.discard('build')
                Activation.objects.filter(pk=act.pk).update(state='ready', job_op='', job_id='')

    def test_sans_activation_state_null(self):
        self.depose()
        self.definit()
        resp = self.cle(self.alice_craft)
        self.assertEqual((resp.status_code, resp.json()['state']), (409, None))


class CompteDeServiceTests(IaTestCase):

    def test_refuse_partout_ailleurs(self):
        tok = svc('craft-lab-admin')
        for method, path in (
                ('get', '/api/me/'), ('get', '/api/providers/'), ('get', '/api/trusted-clients/'),
                ('get', '/api/connections/'), ('get', '/api/keys/'), ('get', '/api/ai/'),
                ('put', '/api/keys/modal/credential/'), ('delete', '/api/keys/modal/credential/'),
                ('post', '/api/ai/craft-lab/activate'), ('delete', '/api/ai/craft-lab/activate'),
                ('post', '/api/ai/craft-lab/rotate'), ('get', '/api/ai/craft-lab/job'),
                ('get', '/api/providers/github/token/'), ('post', '/api/trusted-clients/')):
            with self.subTest(path=path, method=method):
                self.assertEqual(self.call(method, path, tok).status_code, 403)

    def test_admin_cli_refuse_meme_liste(self):
        with self.settings(OAUTH_HUB_AI_APPS={**AI_APPS,
                                              'admin-cli': {'app': 'craft-lab', 'frontend_client': 'admin-cli'}}):
            for azp in CLIENTS_DU_REALM:
                with self.subTest(azp=azp):
                    self.assertIn(self.cle(token('alice', MEMBRE, azp=azp)).status_code, (401, 403))
            resp = self.call('put', '/api/ai/apps/craft-lab/', svc('admin-cli'), DEF_CRAFT)
            self.assertRefuse(resp, "client non autorisé : 'admin-cli'")
            self.assertFalse(AppDefinition.objects.exists())

    def test_frontend_d_une_app_a_ia_n_ouvre_que_sa_cle(self):
        for method, path in (('get', '/api/me/'), ('get', '/api/keys/'), ('get', '/api/ai/'),
                             ('get', '/api/providers/github/token/')):
            with self.subTest(path=path):
                self.assertEqual(self.call(method, path, self.alice_craft).status_code, 403)

    def test_frontend_d_une_app_a_ia_garde_les_controles_humains(self):
        sans_groupe = token('eve', groups=[], azp='craft-lab')
        self.assertRefuse(self.cle(sans_groupe), 'au moins un groupe')
        sans_email = token('eve', MEMBRE, azp='craft-lab', email=None)
        self.assertRefuse(self.cle(sans_email), "claim 'email'")


class ActivationTests(IaTestCase):

    def test_sans_definition_404(self):
        resp = self.active(app='inconnue')
        self.assertEqual((resp.status_code, resp.json()['code']), (404, 'not_found'))

    def test_sans_jeton_not_configured(self):
        self.definit()
        resp = self.active()
        self.assertEqual(resp.status_code, 409)
        self.assertEqual((resp.json()['code'], resp.json()['manage_url']), ('not_configured', '/oauth-hub/keys'))

    def test_parcours_complet(self):
        self.depose()
        self.definit()
        self.assertEqual(self.get('/api/ai/', self.alice).json(), [{
            'app': 'craft-lab', 'title': 'craft-lab', 'provider': 'modal',  # title : v7, repli app
            'services': [{'name': 'chat', 'kind': 'chat', 'model': 'petit-chat', 'gpu': 'L4'},
                         {'name': 'image', 'kind': 'image', 'model': 'dessin', 'gpu': 'cpu'}],
            'activation': None, 'choice': None}])
        self.ex.hold.add('build')
        resp = self.active()
        self.assertEqual(resp.status_code, 202)
        body = resp.json()
        self.assertEqual(set(body), {'app', 'state', 'job_id'})
        self.assertEqual((body['app'], body['state']), ('craft-lab', 'building'))
        build = self.ex.posts[-1]
        self.assertEqual(build['op'], 'build')
        self.assertEqual(build['environment'], 'lab-craft-lab')
        self.assertEqual(build['definition'], DEF_CRAFT)
        job = self.get('/api/ai/craft-lab/job', self.alice).json()
        self.assertEqual(job, {'job_id': body['job_id'], 'state': 'running', 'step': 'deploy:chat',
                               'error_code': None})
        self.assertEqual(self.get('/api/ai/', self.alice).json()[0]['activation']['state'], 'building')
        self.ex.release('build')
        act = self.get('/api/ai/', self.alice).json()[0]['activation']
        self.assertEqual(set(act), {'state', 'endpoints', 'key_id', 'updated_at', 'error_code', 'outdated'})
        self.assertEqual((act['state'], act['endpoints'], act['key_id'], act['error_code'], act['outdated']),
                         ('ready', ENDPOINTS, KEY_ID, None, False))
        self.assertEqual(self.get('/api/ai/craft-lab/job', self.alice).json()['state'], 'succeeded')
        self.assertNotIn(KEY_SECRET, colonnes_brutes('ai_activations'))
        self.assertEqual(self.active().json(), {'app': 'craft-lab', 'state': 'ready'})
        self.assertEqual(self.active().status_code, 200)

    def test_job_inconnu_404(self):
        resp = self.get('/api/ai/craft-lab/job', self.alice)
        self.assertEqual(resp.status_code, 404)

    def test_echec_de_construction(self):
        self.ex.results['build'] = ('failed', None, 'deploy_failed')
        act = self.pret()
        self.assertEqual((act.state, act.error_code), ('error', 'deploy_failed'))
        job = self.get('/api/ai/craft-lab/job', self.alice).json()
        self.assertEqual((job['state'], job['error_code']), ('failed', 'deploy_failed'))
        self.assertEqual(self.cle(self.alice_craft).json()['state'], 'error')

    def test_point_d_acces_hors_fournisseur_refuse(self):
        self.ex.results['build'] = ('succeeded', {
            'endpoints': {'chat': 'https://evil.example', 'image': ENDPOINTS['image']},
            'key_id': KEY_ID, 'key_secret': KEY_SECRET}, None)
        act = self.pret()
        self.assertEqual((act.state, act.error_code, act.key_id), ('error', 'url_missing', ''))

    def test_executeur_perdu(self):
        self.ex.hold.add('build')
        self.pret()
        self.ex.jobs.clear()  # redémarrage de l'exécuteur
        act = self.get('/api/ai/', self.alice).json()[0]['activation']
        self.assertEqual((act['state'], act['error_code']), ('error', 'runner_lost'))

    def test_busy_un_job_a_la_fois_par_utilisateur(self):
        self.ex.hold.add('build')
        self.pret()
        self.definit('lab-admin-admin', 'lab-workspace', DEF_WS)
        resp = self.active(app='lab-workspace')
        self.assertEqual((resp.status_code, resp.json()['code']), (409, 'busy'))
        resp = self.active()
        self.assertEqual((resp.status_code, resp.json()['code']), (409, 'busy'))
        # Un autre utilisateur n'est pas bloqué.
        bob = token('bob', MEMBRE)
        self.depose(bob)
        self.assertEqual(self.active(bob).status_code, 202)

    def test_file_pleine_429(self):
        self.depose()
        self.definit()
        self.ex.queue_full = True
        resp = self.active()
        self.assertEqual(resp.status_code, 429)
        self.assertEqual(resp.json()['code'], 'queue_full')
        self.assertFalse(Activation.objects.exists())

    def test_budget_reached(self):
        self.depose()
        self.definit()
        UserCredential.objects.update(cost_month_usd=28.0, cost_at=timezone.now(), billing_job_id='')
        resp = self.active()
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json(), {'detail': 'Crédit Modal du mois presque épuisé.',
                                       'code': 'budget_reached', 'cost_month_usd': 28.0, 'cap_usd': 28.0})

    def test_ecriture_depuis_une_autre_app_refusee(self):
        self.depose()
        self.definit()
        TrustedClient.objects.create(client_id='lab-admin')
        lab_admin = token('alice', MEMBRE, azp='lab-admin')
        self.assertEqual(self.active(lab_admin).status_code, 403)
        self.assertEqual(self.call('delete', '/api/ai/craft-lab/activate', lab_admin).status_code, 403)
        self.assertEqual(self.get('/api/ai/', lab_admin).status_code, 200)  # lecture (I6)


class RemiseDeCleTests(IaTestCase):

    def test_utilisateur_par_le_frontend_de_l_app(self):
        self.pret()
        resp = self.cle(self.alice_craft)
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(resp['Cache-Control'], 'no-store')
        self.assertEqual(resp.json(), {'app': 'craft-lab', 'auth_scheme': 'modal-proxy',
                                       'key_id': KEY_ID, 'key_secret': KEY_SECRET,
                                       'endpoints': ENDPOINTS})
        trace = KeyHandoff.objects.filter(kind='key').get()
        self.assertEqual((trace.app, trace.owner_uid, trace.azp, trace.ok), ('craft-lab', 'alice', 'craft-lab', True))

    def test_get_refuse(self):
        self.pret()
        self.assertEqual(self.get('/api/ai/craft-lab/key', self.alice_craft).status_code, 405)

    def test_une_app_n_obtient_que_sa_propre_cle(self):
        self.pret()
        self.pret(app='lab-workspace', client='lab-admin-admin', body=DEF_WS)
        for tok, app in ((self.alice_craft, 'lab-workspace'), (self.alice, 'craft-lab'),
                         (token('alice', MEMBRE, azp='code-route'), 'craft-lab'),
                         (svc('craft-lab-admin'), 'lab-workspace'),
                         (svc('code-route-admin'), 'craft-lab')):
            with self.subTest(app=app):
                resp = self.cle(tok, app, {'on_behalf_of': 'sub-alice'} if 'service' in self._uid(tok) else None)
                self.assertEqual((resp.status_code, resp.json()['code']), (403, 'forbidden'))
        lab_admin = token('alice', MEMBRE, azp='lab-admin')
        self.assertEqual(self.cle(lab_admin, 'lab-workspace').status_code, 200)

    def test_on_behalf_of_refuse_a_un_jeton_utilisateur(self):
        self.pret()
        self.pret(token('bob', MEMBRE))
        resp = self.cle(self.alice_craft, body={'on_behalf_of': 'sub-bob'})
        self.assertEqual((resp.status_code, resp.json()['code']), (403, 'forbidden'))

    def test_compte_de_service_au_nom_d_un_utilisateur_qui_a_active(self):
        self.pret()
        tok = svc('craft-lab-admin')
        resp = self.cle(tok, body={'on_behalf_of': 'sub-alice'})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()['key_secret'], KEY_SECRET)
        # Bob n'a rien activé : pas de clé en son nom (son consentement manque).
        bob = token('bob', MEMBRE)
        self.depose(bob)
        resp = self.cle(tok, body={'on_behalf_of': 'sub-bob'})
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json(), {
            'detail': "L'IA de cette application n'est pas activée pour ce compte.",
            'code': 'not_ready', 'state': None, 'manage_url': '/oauth-hub/ai'})
        for body in (None, {'on_behalf_of': ''}, {'on_behalf_of': 5}):
            with self.subTest(body=body):
                resp = self.cle(tok, body=body)
                self.assertEqual((resp.status_code, resp.json()['field']), (400, 'on_behalf_of'))

    def test_not_ready_selon_l_etat(self):
        self.depose()
        self.definit()
        self.assertEqual(self.cle(self.alice_craft).json()['state'], None)
        self.ex.hold.add('build')
        self.active()
        self.assertEqual(self.cle(self.alice_craft).json()['state'], 'building')

    def test_budget_reached(self):
        self.pret()
        UserCredential.objects.update(cost_month_usd=29.2, cost_at=timezone.now(), billing_job_id='')
        resp = self.cle(self.alice_craft)
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json(), {'detail': 'Crédit Modal du mois presque épuisé.',
                                       'code': 'budget_reached', 'cost_month_usd': 29.2, 'cap_usd': 28.0})
        self.assertNotIn(KEY_SECRET, resp.content.decode())

    def test_desactivation_effective_a_l_appel_suivant(self):
        self.pret()
        self.ex.hold.add('destroy')
        resp = self.call('delete', '/api/ai/craft-lab/activate', self.alice)
        self.assertEqual(resp.status_code, 202)
        self.assertEqual(set(resp.json()), {'app', 'state', 'job_id'})
        self.assertEqual(resp.json()['state'], 'stopping')
        destroy = self.ex.posts[-1]
        self.assertEqual((destroy['op'], destroy['key_id'], destroy['environment']),
                         ('destroy', KEY_ID, 'lab-craft-lab'))
        self.assertEqual(self.cle(self.alice_craft).json()['state'], 'stopping')
        self.assertEqual(self.cle(svc('craft-lab-admin'), body={'on_behalf_of': 'sub-alice'}).status_code, 409)
        self.assertNotIn(KEY_SECRET, json.dumps(list(Activation.objects.values_list('key_secret_encrypted'))))
        self.ex.release('destroy')
        self.assertIsNone(self.get('/api/ai/', self.alice).json()[0]['activation'])
        self.assertFalse(Activation.objects.exists())
        self.assertEqual(self.call('delete', '/api/ai/craft-lab/activate', self.alice).status_code, 204)

    def test_desactivation_sans_jeton_retire_le_consentement(self):
        self.pret()
        self.call('delete', '/api/keys/modal/credential/', self.alice)
        self.assertEqual(self.call('delete', '/api/ai/craft-lab/activate', self.alice).status_code, 204)
        self.assertEqual(self.cle(self.alice_craft).status_code, 409)

    def test_rotation_effective_a_l_appel_suivant(self):
        self.pret()
        resp = self.call('post', '/api/ai/craft-lab/rotate', self.alice)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {'app': 'craft-lab', 'key_id': 'wk-CleProxy0002'})
        self.assertEqual(resp['Cache-Control'], 'no-store')
        rot = self.ex.posts[-1]
        self.assertEqual((rot['op'], rot['key_id']), ('rotate', KEY_ID))
        cle = self.cle(self.alice_craft).json()
        self.assertEqual((cle['key_id'], cle['key_secret']), ('wk-CleProxy0002', 'ws-SecretProxy0002'))

    def test_rotation_not_ready(self):
        self.depose()
        self.definit()
        resp = self.call('post', '/api/ai/craft-lab/rotate', self.alice)
        self.assertEqual((resp.status_code, resp.json()['code']), (409, 'not_ready'))

    def test_rotation_par_le_frontend_de_cette_app_seulement(self):
        """v6 : le frontend de l'app fait tourner SA clé ; ni une autre app, ni un compte de service."""
        self.pret()
        self.pret(app='lab-workspace', client='lab-admin-admin', body=DEF_WS)
        TrustedClient.objects.create(client_id='lab-admin')
        lab_admin = token('alice', MEMBRE, azp='lab-admin')
        self.assertEqual(self.call('post', '/api/ai/lab-workspace/rotate', lab_admin).status_code, 200)
        self.assertEqual(self.call('post', '/api/ai/craft-lab/rotate', self.alice_craft).status_code, 200)
        for tok, app in ((lab_admin, 'craft-lab'), (self.alice_craft, 'lab-workspace'),
                         (svc('craft-lab-admin'), 'craft-lab'), (svc('lab-admin-admin'), 'lab-workspace')):
            with self.subTest(app=app):
                resp = self.call('post', f'/api/ai/{app}/rotate', tok)
                self.assertEqual(resp.status_code, 403)

    def test_aucune_mise_en_cache_des_droits(self):
        """Retirer l'app de OAUTH_HUB_AI_APPS coupe l'accès dès l'appel suivant."""
        self.pret()
        self.assertEqual(self.cle(self.alice_craft).status_code, 200)
        with self.settings(OAUTH_HUB_AI_APPS={k: v for k, v in AI_APPS.items() if v['app'] != 'craft-lab'}):
            self.assertRefuse(self.cle(self.alice_craft), 'client non autorisé')
            self.assertRefuse(self.cle(svc('craft-lab-admin'), body={'on_behalf_of': 'sub-alice'}),
                              'client non autorisé')


class SecretJamaisRenduTests(IaTestCase):

    def test_aucune_route_ne_rend_le_jeton_du_compte(self):
        with self.assertLogs('api', level='INFO') as logs:
            self.pret()
            self.ex.results['check'] = ('failed', None, 'credential_refused')
            reponses = [self.depose()]
            self.ex.results['check'] = ('succeeded', {}, None)
            reponses += [
                self.depose(),
                self.get('/api/keys/', self.alice), self.get('/api/ai/', self.alice),
                self.get('/api/ai/craft-lab/job', self.alice),
                self.get('/api/providers/', self.alice), self.get('/api/providers/modal/', self.alice),
                self.get('/api/connections/', self.alice), self.get('/api/me/', self.alice),
                self.call('put', '/api/keys/modal/credential/', self.alice, {'token_id': TOKEN_ID}),
                self.active(), self.cle(self.alice_craft),
                self.call('post', '/api/ai/craft-lab/rotate', self.alice),
                self.call('delete', '/api/ai/craft-lab/activate', self.alice),
            ]
        for resp in reponses:
            texte = resp.content.decode()
            self.assertNotIn(TOKEN_ID, texte)
            self.assertNotIn(TOKEN_SECRET, texte)
        journal = '\n'.join(logs.output)
        for secret in (TOKEN_ID, TOKEN_SECRET, KEY_SECRET, 'ws-SecretProxy0002', RUNNER_KEY):
            self.assertNotIn(secret, journal)
        brut = colonnes_brutes('user_credentials') + colonnes_brutes('ai_activations') \
            + colonnes_brutes('key_handoffs') + colonnes_brutes('app_definitions')
        for secret in (TOKEN_ID, TOKEN_SECRET, KEY_SECRET, 'ws-SecretProxy0002'):
            self.assertNotIn(secret, brut)

    def test_key_secret_seulement_dans_la_remise(self):
        self.pret()
        for resp in (self.get('/api/ai/', self.alice), self.get('/api/ai/craft-lab/job', self.alice),
                     self.active(), self.get('/api/keys/', self.alice)):
            self.assertNotIn(KEY_SECRET, resp.content.decode())
        self.assertIn(KEY_SECRET, self.cle(self.alice_craft).content.decode())

    def test_la_cle_de_l_executeur_n_est_jamais_rendue(self):
        self.pret()
        self.ex.down = True
        for resp in (self.active(app='craft-lab'), self.get('/api/ai/', self.alice)):
            self.assertNotIn(RUNNER_KEY, resp.content.decode())
            self.assertLess(resp.status_code, 500)
