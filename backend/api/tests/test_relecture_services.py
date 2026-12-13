"""Relecture « services » du 2026-12-13 : redirections jamais suivies vers
`token_url`/`account_url`, claim `sub` exigé."""
from __future__ import annotations

import time

import jwt

from api.models import Connection, UserCredential

from .base import _RSA, MEMBRE, HubTestCase, make_provider, reponse, token
from .test_flux import query
from .test_ia import IaTestCase, TOKEN_ID, TOKEN_SECRET


class RedirectionsNonSuiviesTests(HubTestCase):
    """`token_url` et `account_url` sont éditables : aucun 3xx n'est suivi."""

    def setUp(self) -> None:
        super().setUp()
        make_provider(account_url='https://forge.example/api/user')
        self.alice = token('alice')

    def _depart(self) -> str:
        resp = self.get('/api/providers/forge/authorize/', self.alice)
        self.assertEqual(resp.status_code, 200, resp.content)
        return query(resp.json()['authorization_url'])['state']

    def test_echange_et_profil_sans_suivre_de_redirection(self):
        self.simule_jeton({'access_token': 'gho_x', 'token_type': 'bearer'})
        self.http_get.side_effect = None
        self.http_get.return_value = reponse(200, {'login': 'alice-forge'})
        resp = self.client.get('/api/callback/forge/', {'state': self._depart(), 'code': 'c'})
        self.assertEqual(resp.status_code, 302)
        self.assertIs(self.http_post.call_args.kwargs.get('allow_redirects'), False)
        self.assertIs(self.http_get.call_args.kwargs.get('allow_redirects'), False)

    def test_un_307_du_site_est_un_echec_d_echange(self):
        self.http_post.side_effect = None
        self.http_post.return_value = reponse(307, None)
        resp = self.client.get('/api/callback/forge/', {'state': self._depart(), 'code': 'c'})
        self.assertEqual(query(resp['Location'])['oauth_error_code'], 'exchange_failed')
        self.assertFalse(Connection.objects.exists())


class SubExigeTests(IaTestCase):

    @staticmethod
    def _sans_sub(uid: str) -> str:
        claims = {'preferred_username': uid, 'email': f'{uid}@ssolab.local',
                  'groups': MEMBRE, 'azp': 'oauth-hub',
                  'exp': int(time.time()) + 300, 'iat': int(time.time()) - 5}
        return jwt.encode(claims, _RSA, algorithm='RS256')

    def test_jeton_humain_sans_sub_refuse(self):
        self.assertRefuse(self.get('/api/me/', self._sans_sub('alice')), "'sub'")

    def test_deux_comptes_sans_sub_ne_partagent_pas_une_cle(self):
        for uid in ('alice', 'bob'):
            resp = self.call('put', '/api/keys/modal/credential/', self._sans_sub(uid),
                             {'token_id': TOKEN_ID, 'token_secret': TOKEN_SECRET})
            self.assertRefuse(resp)
        self.assertFalse(UserCredential.objects.filter(owner_sub='').exists())
