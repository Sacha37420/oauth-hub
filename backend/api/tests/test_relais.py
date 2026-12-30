"""IA au choix : Mistral et Albert relayés par oauth-hub (HTTP du fournisseur simulé)."""
from __future__ import annotations

from importlib import import_module
from types import SimpleNamespace
from unittest import mock

import requests
from django.apps import apps as django_apps

from api import relay
from api.models import Activation, AiChoice, Provider, UserCredential

from .base import MEMBRE, colonnes_brutes, reponse, token
from .test_ia import DEF_CRAFT, IaTestCase, svc

CLE = 'cle-mistral-SECRETE-0123456789'
DEF = {'version': 1, 'provider': 'modal', 'alternatives': ['mistral', 'albert'],
       'services': [{'name': 'chat', 'kind': 'chat', 'model': 'petit-chat'}]}
MESSAGES = [{'role': 'user', 'content': 'bonjour'}]
REPONSE = {'choices': [{'index': 0, 'finish_reason': 'stop',
                        'message': {'role': 'assistant', 'content': 'salut'}}],
           'usage': {'prompt_tokens': 3, 'completion_tokens': 1}, 'id': 'cmpl-1'}
RELAIS = '/api/ai/craft-lab/relay/v1/chat/completions'
CHOIX = '/api/ai/craft-lab/choice'


class RelaisTests(IaTestCase):

    def setUp(self):
        super().setUp()
        import_module('api.migrations.0009_seed_mistral_albert').seed(django_apps, None)
        # Un double du module entier : `requests.get` est aussi celui du faux exécuteur Modal.
        self.f_get = mock.Mock(return_value=reponse(200, {'data': []}))
        self.f_post = mock.Mock(return_value=reponse(200, REPONSE))
        self._patch('api.relay.requests', new=SimpleNamespace(
            get=self.f_get, post=self.f_post, Timeout=requests.Timeout,
            RequestException=requests.RequestException, exceptions=requests.exceptions))
        self.assertEqual(self.definit(body=DEF).status_code, 200)

    def depose_cle(self, slug='mistral', tok=None, cle=CLE):
        return self.call('put', f'/api/keys/{slug}/credential/', tok or self.alice, {'api_key': cle})

    def choisit(self, provider='mistral', tok=None, **extra):
        return self.call('put', CHOIX, tok or self.alice, {'provider': provider, **extra})

    def remise(self, tok=None):
        """Ce que reçoit `lab_ai` : identifiant, ticket, adresse du relais."""
        self.depose_cle()
        self.assertEqual(self.choisit().status_code, 200)
        r = self.cle(tok or self.alice_craft)
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    def relaie(self, secret, url=RELAIS, **payload):
        return self.call('post', url, None, {'messages': MESSAGES, **payload},
                         HTTP_MODAL_KEY='lab-relay', HTTP_MODAL_SECRET=secret)

    # ── Clé du compte ─────────────────────────────────────────────────────────
    def test_cle_verifiee_puis_chiffree(self):
        r = self.depose_cle()
        self.assertEqual(r.status_code, 200, r.content)
        url, kw = self.f_get.call_args.args[0], self.f_get.call_args.kwargs
        self.assertEqual(url, 'https://api.mistral.ai/v1/models')
        self.assertEqual(kw['headers'], {'Authorization': f'Bearer {CLE}'})
        self.assertFalse(kw['allow_redirects'])
        self.assertNotIn(CLE, colonnes_brutes('user_credentials'))
        self.assertEqual(self.ex.posts, [])   # l'exécuteur Modal n'y est pour rien

    def test_cle_refusee_ou_fournisseur_en_panne_rien_enregistre(self):
        cas = [(reponse(401, {}), 400, 'credential_refused'), (reponse(500, {}), 503, 'modal_unavailable'),
               (requests.ConnectionError('https://…secret'), 503, 'modal_unavailable')]
        for effet, statut, code in cas:
            with self.subTest(code=code, statut=statut):
                self.f_get.side_effect = [effet]
                r = self.depose_cle()
                self.assertEqual((r.status_code, r.json()['code']), (statut, code))
                self.assertNotIn('secret', r.content.decode())
        self.assertFalse(UserCredential.objects.exists())

    # ── Choix ─────────────────────────────────────────────────────────────────
    def test_choix_rendu_avec_la_liste_puis_retour_a_modal(self):
        c = self.get('/api/ai/', self.alice).json()[0]['choice']
        self.assertEqual((c['provider'], c['model']), ('modal', None))
        self.assertEqual([(o['provider'], o['configured']) for o in c['options']],
                         [('mistral', False), ('albert', False)])
        c = self.choisit('albert', model='openweight-small').json()
        self.assertEqual((c['provider'], c['model']), ('albert', 'openweight-small'))
        self.assertEqual(self.choisit().json()['model'], 'mistral-medium-latest')
        self.assertEqual(self.choisit('modal').json()['provider'], 'modal')
        self.assertFalse(AiChoice.objects.exists())

    def test_choix_refuses(self):
        for corps in ({'provider': 'inconnu'}, {'provider': 'mistral', 'model': 'gpt'}, {}, {'provider': ['x']}):
            with self.subTest(corps=corps):
                self.assertEqual(self.call('put', CHOIX, self.alice, corps).status_code, 400)
        self.assertEqual(self.choisit(tok=self.alice_craft).status_code, 403)       # depuis une app
        self.assertEqual(self.choisit(tok=svc('craft-lab-admin')).status_code, 403)

    def test_executeur_ne_recoit_jamais_alternatives(self):
        """L'exécuteur n'admet que version, provider, services, title : tout autre champ est refusé."""
        self.ex.results['runtime'] = ('succeeded', {'services': {}}, None)
        self.pret()
        self.get('/api/ai/craft-lab/runtime', self.alice_craft)
        self.call('delete', '/api/ai/craft-lab/activate', self.alice)
        envois = {p['op']: p['definition'] for p in self.ex.posts if 'definition' in p}
        self.assertEqual(set(envois), {'build', 'runtime', 'destroy'})
        for op, definition in envois.items():
            with self.subTest(op=op):
                self.assertEqual(definition, {k: v for k, v in DEF.items() if k != 'alternatives'})

    def test_etat_du_modele_suit_le_choix(self):
        url = '/api/ai/craft-lab/runtime'
        self.pret()
        self.choisit()
        self.assertEqual(self.get(url, self.alice_craft).json()['code'], 'not_ready')      # pas de clé
        self.depose_cle()
        corps = self.get(url, self.alice_craft).json()
        self.assertEqual((corps['provider'], corps['services']['chat']['state'], corps['refreshing']),
                         ('mistral', 'ready', False))
        UserCredential.objects.filter(provider_id='mistral').update(refused=True)
        self.assertEqual(self.get(url, self.alice_craft).json()['state'], 'error')
        self.assertEqual([p for p in self.ex.posts if p['op'] == 'runtime'], [])            # Modal pas interrogé
        self.choisit('modal')
        self.assertEqual(self.get(url, self.alice_craft).json()['provider'], 'modal')

    def test_app_sans_alternatives(self):
        self.definit(body=DEF_CRAFT)
        self.assertIsNone(self.get('/api/ai/', self.alice).json()[0]['choice'])
        self.assertEqual(self.choisit().status_code, 400)

    def test_alternatives_validees_et_hors_empreinte(self):
        self.assertFalse(self.definit(body={k: v for k, v in DEF.items() if k != 'alternatives'}).json()['changed'])
        for valeur in ([], 'mistral', ['modal'], ['mistral', 'mistral'], [{}], ['github']):
            with self.subTest(valeur=valeur):
                r = self.definit(body={**DEF, 'alternatives': valeur})
                self.assertEqual((r.status_code, r.json()['field']), (400, 'alternatives'))
        r = self.definit(body={**DEF_CRAFT, 'alternatives': ['mistral']})   # service « image »
        self.assertEqual(r.json()['field'], 'alternatives')

    # ── Remise ────────────────────────────────────────────────────────────────
    def test_la_remise_est_un_ticket_jamais_la_cle(self):
        corps = self.remise()
        self.assertEqual(corps['endpoints'], {'chat': 'http://oauth-hub-backend:8000/api/ai/craft-lab/relay'})
        self.assertNotIn(CLE, str(corps))
        r = self.cle(svc('craft-lab-admin'), body={'on_behalf_of': 'sub-alice'})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.relaie(r.json()['key_secret']).status_code, 200)

    def test_sans_cle_not_ready(self):
        self.choisit()
        r = self.cle(self.alice_craft)
        self.assertEqual((r.status_code, r.json()['code'], r.json()['state']), (409, 'not_ready', None))

    def test_le_choix_d_alice_ne_change_rien_pour_bob(self):
        self.remise()
        self.assertEqual(self.cle(self.bob_craft).status_code, 409)

    def test_modal_reste_servi_sans_choix(self):
        self.pret(body=DEF)
        self.assertTrue(self.cle(self.alice_craft).json()['endpoints']['chat'].endswith('.modal.run'))
        self.assertEqual(Activation.objects.get().state, 'ready')

    # ── Relais ────────────────────────────────────────────────────────────────
    def test_appel_relaye(self):
        ticket = self.remise()['key_secret']
        r = self.relaie(ticket, max_tokens=50, temperature=0, model='autre', stream=True)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['choices'][0]['message']['content'], 'salut')
        self.assertEqual(self.f_post.call_args.args[0], 'https://api.mistral.ai/v1/chat/completions')
        self.assertEqual(self.f_post.call_args.kwargs['json'], {
            'messages': MESSAGES, 'max_tokens': 50, 'temperature': 0, 'model': 'mistral-medium-latest'})
        self.assertFalse(self.f_post.call_args.kwargs['allow_redirects'])

    def test_ticket_invalide_perime_ou_d_une_autre_app(self):
        ticket = self.remise()['key_secret']
        for secret in ('', 'x', ticket + 'x', CLE):
            with self.subTest(secret=secret[:3]):
                self.assertEqual(self.relaie(secret).status_code, 403)
        self.assertEqual(self.relaie(ticket, url=RELAIS.replace('craft-lab', 'code-route')).status_code, 403)
        with mock.patch('django.core.signing.time.time', return_value=__import__('time').time() + 301):
            self.assertEqual(self.relaie(ticket).status_code, 403)
        self.f_post.assert_not_called()

    def test_changer_d_avis_ou_retirer_la_cle_vaut_tout_de_suite(self):
        ticket = self.remise()['key_secret']
        self.choisit('albert')
        self.assertEqual(self.relaie(ticket).status_code, 409)
        self.choisit('mistral')
        self.call('delete', '/api/keys/mistral/credential/', self.alice)
        self.assertEqual(self.relaie(ticket).status_code, 409)
        self.f_post.assert_not_called()

    def test_fournisseur_desactive_par_le_lab(self):
        ticket = self.remise()['key_secret']
        Provider.objects.filter(pk='mistral').update(enabled=False)
        self.assertEqual(self.relaie(ticket).status_code, 409)

    def test_echecs_du_fournisseur(self):
        ticket = self.remise()['key_secret']
        cas = [(reponse(429, {}), 503), (reponse(500, {}), 502), (reponse(302, {}), 502),
               (requests.Timeout('u'), 504), (requests.ConnectionError(CLE), 502),
               (reponse(200, None), 502), (reponse(200, {'choices': []}), 502)]
        for effet, attendu in cas:
            with self.subTest(attendu=attendu, effet=type(effet).__name__):
                self.f_post.side_effect = [effet]
                r = self.relaie(ticket)
                self.assertEqual(r.status_code, attendu)
                self.assertNotIn(CLE, r.content.decode())

    def test_cle_revoquee_signalee_jusqu_au_remplacement(self):
        ticket = self.remise()['key_secret']
        self.f_post.side_effect = [reponse(401, {})]
        self.assertEqual(self.relaie(ticket).status_code, 502)
        self.assertEqual(self.cle(self.alice_craft).json()['state'], 'error')
        self.assertTrue(self.get('/api/ai/', self.alice).json()[0]['choice']['options'][0]['refused'])
        self.f_post.side_effect = None
        self.depose_cle()
        self.assertEqual(self.cle(self.alice_craft).status_code, 200)

    def test_schema_refuse_par_le_modele_repli_json_libre(self):
        ticket = self.remise()['key_secret']
        self.f_post.side_effect = [reponse(400, {}), reponse(200, REPONSE)]
        fmt = {'type': 'json_schema', 'json_schema': {'name': 'r', 'schema': {}}}
        self.assertEqual(self.relaie(ticket, response_format=fmt).status_code, 200)
        self.assertEqual([c.kwargs['json']['response_format']['type'] for c in self.f_post.call_args_list],
                         ['json_schema', 'json_object'])

    def test_contenu_en_morceaux_rendu_en_texte(self):
        self.f_post.return_value = reponse(200, {'choices': [{'finish_reason': 'stop', 'message': {
            'content': [{'type': 'thinking', 'thinking': []}, {'type': 'text', 'text': 'oui'}]}}]})
        r = self.relaie(self.remise()['key_secret'])
        self.assertEqual(r.json()['choices'][0]['message']['content'], 'oui')

    def test_relais_plein_503(self):
        ticket = self.remise()['key_secret']
        with mock.patch('api.views_relay._slots') as slots:
            slots.acquire.return_value = False
            self.assertEqual(self.relaie(ticket).status_code, 503)
