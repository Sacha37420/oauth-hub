"""Envoi d'emails : comptes SMTP, choix du compte, cloisonnement de la route d'envoi.

Le serveur SMTP est un vrai serveur (socket locale) ; seule la résolution d'adresse est remplacée,
puisque la règle de production refuse justement une adresse locale.
"""
from __future__ import annotations

import base64
import socket
import threading
from datetime import timedelta
from email import message_from_bytes, policy
from unittest import mock

from django.test import SimpleTestCase, override_settings
from django.utils import timezone

from api import smtp
from api.models import MailApp, MailLog, SmtpAccount, TrustedClient

from .base import AUTRE_RSA, DEV, HubTestCase, colonnes_brutes, token

MDP = 'mot-de-passe-SECRET-0123'
COMPTE = {'host': 'smtp.exemple.fr', 'port': 587, 'security': 'starttls',
          'username': 'alice', 'password': MDP, 'from_email': 'alice@exemple.fr'}
ADMINS = ['admins', 'famille']
ENVOI = '/api/mail/send'
MESSAGE = {'to': ['client@exemple.org'], 'subject': 'Bonjour', 'text': 'Contenu é'}


class FauxServeur(threading.Thread):
    """Un serveur SMTP minimal : une connexion à la fois, garde les messages reçus."""

    def __init__(self, auth='ok', refuse=()):
        super().__init__(daemon=True)
        self.auth, self.refuse, self.messages, self.commandes = auth, refuse, [], []
        self.sock = socket.create_server(('127.0.0.1', 0))
        self.port = self.sock.getsockname()[1]
        self.start()

    def run(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn, conn.makefile('rb') as lit:
                self.session(conn, lit)

    def session(self, conn, lit):
        def dit(texte):
            conn.sendall(texte.encode() + b'\r\n')
        dit('220 faux')
        for brut in lit:
            cmd = brut.decode().strip()
            self.commandes.append(cmd)
            mot = cmd.upper()
            if mot.startswith('EHLO'):
                dit('250-faux\r\n250 AUTH PLAIN')
            elif mot.startswith('AUTH'):
                if self.auth == 'coupe':
                    return
                # Un serveur bavard, qui recopie ce qu'il a reçu.
                dit('235 ok' if self.auth == 'ok' else f'535 refus de {MDP} ({cmd.split()[-1]})')
            elif mot.startswith('RCPT') and any(r in cmd for r in self.refuse):
                dit('550 inconnu')
            elif mot == 'DATA':
                dit('354 go')
                corps = b''
                for ligne in lit:
                    if ligne == b'.\r\n':
                        break
                    corps += ligne
                self.messages.append(message_from_bytes(corps, policy=policy.default))
                dit('250 recu')
            elif mot == 'QUIT':
                dit('221 bye')
                return
            else:
                dit('250 ok')


class TransportTests(SimpleTestCase):

    def serveur(self, **kw):
        s = FauxServeur(**kw)
        self.addCleanup(s.sock.close)
        p = mock.patch.object(smtp, '_public_address', return_value='127.0.0.1')
        p.start()
        self.addCleanup(p.stop)
        return s, {**COMPTE, 'port': s.port, 'security': 'none'}

    def test_message_complet_recu(self):
        s, compte = self.serveur()
        msg = smtp.read_message({**MESSAGE, 'html': '<p>é</p>', 'from_name': 'Le Lab', 'reply_to': 'r@exemple.org',
                                 'attachments': [{'name': 'reçu.pdf', 'type': 'application/pdf',
                                                  'content': base64.b64encode(b'%PDF-x').decode()}]})
        self.assertEqual(smtp.send(compte, msg), [])
        recu, = s.messages
        self.assertEqual(recu['From'], 'Le Lab <alice@exemple.fr>')
        self.assertEqual((recu['To'], recu['Subject'], recu['Reply-To']),
                         ('client@exemple.org', 'Bonjour', 'r@exemple.org'))
        self.assertEqual(recu.get_body(('plain',)).get_content().strip(), 'Contenu é')
        self.assertIn('<p>é</p>', recu.get_body(('html',)).get_content())
        jointe, = recu.iter_attachments()
        self.assertEqual((jointe.get_filename(), jointe.get_content()), ('reçu.pdf', b'%PDF-x'))

    def test_refus_ne_montre_jamais_le_mot_de_passe(self):
        _, compte = self.serveur(auth='refus')
        with self.assertRaises(smtp.SendError) as ctx:
            smtp.send(compte, smtp.read_message(MESSAGE))
        detail = ctx.exception.detail
        self.assertIn('refusé', detail)
        self.assertNotIn(MDP, detail)
        self.assertNotIn(base64.b64encode(f'\0alice\0{MDP}'.encode()).decode(), detail)

    def test_coupure_a_l_authentification(self):
        """Ce que fait Gmail avec un mot de passe d'application périmé."""
        _, compte = self.serveur(auth='coupe')
        with self.assertRaises(smtp.SendError) as ctx:
            smtp.send(compte, smtp.read_message(MESSAGE))
        self.assertIn('probablement périmé', ctx.exception.detail)

    def test_destinataire_refuse_parmi_d_autres(self):
        s, compte = self.serveur(refuse=('absent@',))
        msg = smtp.read_message({**MESSAGE, 'to': ['client@exemple.org', 'absent@exemple.org']})
        self.assertEqual(smtp.send(compte, msg), ['absent@exemple.org'])
        self.assertEqual(len(s.messages), 1)

    def test_starttls_absent_n_envoie_pas_en_clair(self):
        s, compte = self.serveur()
        with self.assertRaises(smtp.SendError):
            smtp.send({**compte, 'security': 'starttls'}, smtp.read_message(MESSAGE))
        self.assertEqual(s.messages, [])
        self.assertFalse([c for c in s.commandes if c.upper().startswith('AUTH')])

    def test_adresse_interne_refusee(self):
        for ip in ('127.0.0.1', '10.0.0.3', '172.18.0.5', '192.168.1.1', '169.254.169.254', '100.64.0.1'):
            with self.subTest(ip=ip), \
                    mock.patch('api.smtp.socket.getaddrinfo', return_value=[(socket.AF_INET, 1, 6, '', (ip, 25))]), \
                    mock.patch('api.smtp.socket.create_connection') as connexion:
                with self.assertRaises(smtp.SendError):
                    smtp.send(COMPTE, smtp.read_message(MESSAGE))
                connexion.assert_not_called()


class ValidationTests(SimpleTestCase):

    def refuse(self, champ, fn, *args):
        with self.assertRaises(smtp.Invalid) as ctx:
            fn(*args)
        self.assertEqual(ctx.exception.field, champ)

    def test_message(self):
        piece = {'name': 'a', 'type': 'text/plain', 'content': 'YQ=='}
        for champ, corps in [
            ('to', {'to': []}), ('to', {'to': 'a@b.fr'}), ('to', {'to': ['a@b.fr\nBcc: x@y.fr']}),
            ('to', {'to': ['a@b.fr, c@d.fr']}), ('to', {'to': [f'a{i}@b.fr' for i in range(21)]}),
            ('subject', {'subject': 'x\r\nBcc: a@b.fr'}), ('subject', {'subject': ''}),
            ('from_name', {'from_name': 'x\ny'}), ('reply_to', {'reply_to': 'nul'}),
            ('text', {'text': ''}), ('text', {'text': 3}), ('', {'cc': ['a@b.fr']}),
            ('attachments', {'attachments': [{**piece, 'content': '???'}]}),
            ('attachments', {'attachments': [{**piece, 'content': None}]}),
            ('attachments', {'attachments': [{**piece, 'type': 'message/rfc822'}]}),
            ('attachments', {'attachments': [{**piece, 'name': 'a\nb'}]}),
            ('attachments', {'attachments': [piece] * 6}),
            ('attachments', {'attachments': [{**piece, 'content': 'A' * 7_200_000}]}),
        ]:
            with self.subTest(champ=champ, corps=str(corps)[:60]):
                self.refuse(champ, smtp.read_message, {**MESSAGE, **corps})

    def test_compte(self):
        for champ, corps in [
            ('host', {'host': 'http://x'}), ('port', {'port': '587'}), ('port', {'port': True}),
            ('security', {'security': 'tls'}), ('from_email', {'from_email': 'x'}),
            ('password', {'password': 'é'}), ('security', {'security': 'none'}),
            ('username', {'username': ''}), ('password', {'password': ''}), ('', {'autre': 1}),
        ]:
            with self.subTest(champ=champ, corps=corps):
                self.refuse(champ, smtp.validate, {**COMPTE, **corps})

    def test_mot_de_passe_garde_seulement_si_le_serveur_ne_change_pas(self):
        sans = {k: v for k, v in COMPTE.items() if k != 'password'}
        self.assertEqual(smtp.validate({**sans, 'from_email': 'b@exemple.fr'}, COMPTE)['password'], MDP)
        for change in ({'host': 'smtp.pirate.fr'}, {'port': 25}, {'username': 'bob'}, {'security': 'ssl'}):
            with self.subTest(change=change):
                self.refuse('password', smtp.validate, {**sans, **change}, COMPTE)
        self.assertEqual(smtp.validate({**sans, 'username': '', 'security': 'none'}, COMPTE)['password'], '')


@override_settings(OAUTH_HUB_LAB_ADMIN_GROUPS={'admins'}, OAUTH_HUB_MAIL_MAX_PER_HOUR=100, OAUTH_HUB_AI_APPS={})
class SmtpTestCase(HubTestCase):

    def setUp(self):
        super().setUp()
        self.envoi = self._patch('api.views_smtp.smtp.send', return_value=[])
        self.alice, self.admin = token('alice'), token('sacha', ADMINS)

    def pose(self, tok, url='/api/smtp/', **extra):
        r = self.call('put', url, tok, {**COMPTE, **extra})
        self.assertEqual(r.status_code, 200, r.content)
        return r

    def service(self, client='mon-app-admin', **kw):
        return token(f'service-account-{client}', None, client, email=None, **kw)

    def autorise(self, **extra):
        r = self.call('put', '/api/smtp/apps/mon-app/', self.admin, {'owner_uid': 'sacha', **extra})
        self.assertEqual(r.status_code, 200, r.content)

    def envoie(self, tok=None, preuve=None, **extra):
        entetes = {'HTTP_X_LAB_USER_TOKEN': preuve} if preuve else {}
        return self.call('post', ENVOI, tok or self.service(), {**MESSAGE, **extra}, **entetes)


class ComptesTests(SmtpTestCase):

    def test_chacun_le_sien_et_le_mot_de_passe_ne_ressort_pas(self):
        r = self.pose(self.alice)
        self.assertNotIn(MDP, r.content.decode())
        self.assertNotIn(MDP, colonnes_brutes('smtp_accounts'))
        r = self.get('/api/smtp/', self.alice)
        self.assertNotIn(MDP, r.content.decode())
        self.assertTrue(r.json()['mine']['has_password'])
        self.assertIsNone(self.get('/api/smtp/', token('bob')).json()['mine'])
        self.assertEqual(self.call('delete', '/api/smtp/', token('bob')).status_code, 204)
        self.assertEqual(SmtpAccount.objects.count(), 1)

    def test_modification_garde_le_mot_de_passe(self):
        self.pose(self.alice)
        self.pose(self.alice, password='', from_email='autre@exemple.fr')
        compte = SmtpAccount.objects.get()
        self.assertEqual((compte.as_dict()['password'], compte.from_email), (MDP, 'autre@exemple.fr'))
        r = self.call('put', '/api/smtp/', self.alice, {**COMPTE, 'password': '', 'host': 'smtp.pirate.fr'})
        self.assertEqual((r.status_code, r.json()['field']), (400, 'password'))

    def test_repli_reserve_aux_admins(self):
        for tok in (self.alice, token('dev', DEV)):
            for methode, url in (('put', 'fallback/'), ('delete', 'fallback/'), ('post', 'fallback/test'),
                                 ('get', 'apps/'), ('put', 'apps/mon-app/'), ('delete', 'apps/mon-app/')):
                with self.subTest(methode=methode, url=url):
                    self.assertEqual(self.call(methode, f'/api/smtp/{url}', tok, COMPTE).status_code, 403)
        self.pose(self.admin, '/api/smtp/fallback/')
        vu = self.get('/api/smtp/', self.alice).json()
        self.assertEqual((vu['has_fallback'], 'fallback' in vu), (True, False))
        vu = self.get('/api/smtp/', self.admin).json()
        self.assertEqual((vu['fallback']['host'], vu['mine']), ('smtp.exemple.fr', None))

    def test_ecriture_depuis_l_interface_seulement(self):
        TrustedClient.objects.create(client_id='autre-app')
        tok = token('sacha', ADMINS, 'autre-app')
        for methode, url in (('put', ''), ('delete', ''), ('post', 'test'), ('put', 'fallback/'), ('put', 'apps/x/')):
            with self.subTest(url=url):
                self.assertEqual(self.call(methode, f'/api/smtp/{url}', tok, COMPTE).status_code, 403)

    def test_anonyme_refuse(self):
        for methode, url in (('get', '/api/smtp/'), ('put', '/api/smtp/'), ('post', ENVOI), ('get', '/api/smtp/apps/')):
            self.assertRefuse(self.call(methode, url))

    def test_essai_vers_sa_propre_adresse_et_espace(self):
        self.assertEqual(self.call('post', '/api/smtp/test', self.alice).status_code, 404)
        self.pose(self.alice)
        r = self.call('post', '/api/smtp/test', self.alice, {'to': ['autre@exemple.org']})
        self.assertEqual((r.status_code, r.json()['to']), (200, 'alice@ssolab.local'))
        self.assertEqual(self.envoi.call_args.args[1]['to'], ['alice@ssolab.local'])
        self.assertEqual(self.call('post', '/api/smtp/test', self.alice).status_code, 429)
        self.assertEqual(self.envoi.call_count, 1)

    def test_essai_en_echec_visible_sur_le_compte(self):
        self.pose(self.alice)
        self.envoi.side_effect = smtp.SendError('refus')
        r = self.call('post', '/api/smtp/test', self.alice)
        self.assertEqual((r.status_code, r.json()['code']), (502, 'smtp_error'))
        self.assertEqual(self.get('/api/smtp/', self.alice).json()['mine']['last_error'], 'refus')


class AppsTests(SmtpTestCase):

    def test_saisies_refusees(self):
        for champ, url, corps in [
            ('owner_uid', 'mon-app', {}), ('app', 'Mon_App', {'owner_uid': 'a'}),
            ('service_client', 'mon-app', {'owner_uid': 'a', 'service_client': 'admin-cli'}),
            ('frontend_client', 'mon-app', {'owner_uid': 'a', 'frontend_client': 'admin-cli'}),
            ('service_client', 'mon-app', {'owner_uid': 'a', 'service_client': 'mon-app'}),
            ('service_client', 'mon-app', {'owner_uid': 'a', 'service_client': 'oauth-hub'}),
            ('enabled', 'mon-app', {'owner_uid': 'a', 'enabled': 'non'}),
        ]:
            with self.subTest(champ=champ, corps=corps):
                r = self.call('put', f'/api/smtp/apps/{url}/', self.admin, corps)
                self.assertEqual((r.status_code, r.json()['field']), (400, champ))
        self.autorise()
        r = self.call('put', '/api/smtp/apps/autre/', self.admin,
                      {'owner_uid': 'a', 'service_client': 'mon-app-admin'})
        self.assertEqual(r.status_code, 400)

    def test_valeurs_par_defaut_et_liste(self):
        self.autorise()
        ligne, = self.get('/api/smtp/apps/', self.admin).json()
        self.assertEqual((ligne['service_client'], ligne['frontend_client'], ligne['owner_uid'], ligne['enabled']),
                         ('mon-app-admin', 'mon-app', 'sacha', True))


class EnvoiTests(SmtpTestCase):

    def setUp(self):
        super().setUp()
        self.autorise()

    def expediteur(self):
        return self.envoi.call_args.args[0]['from_email']

    def test_ordre_personne_proprietaire_repli(self):
        preuve = token('alice', azp='mon-app')
        r = self.envoie(preuve=preuve)
        self.assertEqual((r.status_code, r.json()['code'], r.json()['manage_url']), (409, 'no_smtp', '/oauth-hub/email'))
        self.pose(self.admin, '/api/smtp/fallback/', from_email='repli@exemple.fr')
        r = self.envoie(preuve=preuve)
        self.assertEqual((r.json()['source'], self.expediteur()), ('fallback', 'repli@exemple.fr'))
        self.pose(self.admin, from_email='sacha@exemple.fr')
        r = self.envoie(preuve=preuve)
        self.assertEqual((r.json()['source'], self.expediteur()), ('owner', 'sacha@exemple.fr'))
        self.pose(self.alice)
        r = self.envoie(preuve=preuve)
        self.assertEqual((r.json()['source'], self.expediteur()), ('user', 'alice@exemple.fr'))
        # Sans personne connectée : le propriétaire, jamais le compte d'alice.
        self.assertEqual(self.envoie().json()['source'], 'owner')

    def test_echec_ne_passe_pas_au_compte_suivant(self):
        self.pose(self.alice)
        self.pose(self.admin, '/api/smtp/fallback/')
        self.envoi.side_effect = smtp.SendError('refus')
        r = self.envoie(preuve=token('alice', azp='mon-app'))
        self.assertEqual((r.status_code, r.json()['code'], r.json()['source']), (502, 'smtp_error', 'user'))
        self.assertEqual(self.envoi.call_count, 1)
        self.assertEqual(MailLog.objects.get().code, 'smtp_error')

    def test_preuve_invalide_refusee_sans_envoi(self):
        self.pose(self.admin, '/api/smtp/fallback/')
        self.pose(self.alice)
        for nom, preuve in [('autre app', token('alice')), ('expiré', token('alice', azp='mon-app', exp_in=-10)),
                            ('admin-cli', token('alice', azp='admin-cli')), ('illisible', 'n-importe-quoi'),
                            ('compte de service', self.service())]:
            with self.subTest(nom):
                r = self.envoie(preuve=preuve)
                self.assertEqual((r.status_code, r.json()['code']), (403, 'user_token_invalid'))
        self.envoi.assert_not_called()

    def test_jeton_d_une_personne_ne_suffit_pas(self):
        """Le navigateur le détient : il ne doit pas ouvrir l'envoi, même à un admin."""
        self.pose(self.admin, '/api/smtp/fallback/')
        TrustedClient.objects.create(client_id='mon-app')
        for tok in (self.admin, token('sacha', ADMINS, 'mon-app'),
                    # une personne passée par le client de service n'est pas ce client
                    token('sacha', ADMINS, 'mon-app-admin')):
            self.assertRefuse(self.envoie(tok))
        self.envoi.assert_not_called()

    def test_app_inconnue_ou_suspendue(self):
        self.pose(self.admin, '/api/smtp/fallback/')
        self.assertRefuse(self.envoie(self.service('autre-admin')))
        self.assertEqual(self.envoie().status_code, 200)
        self.autorise(enabled=False)
        self.assertRefuse(self.envoie())
        MailApp.objects.all().delete()
        self.assertRefuse(self.envoie())

    def test_le_compte_de_service_n_ouvre_rien_d_autre(self):
        for methode, url in (('get', '/api/me/'), ('get', '/api/smtp/'), ('put', '/api/smtp/'), ('get', '/api/keys/'),
                             ('get', '/api/connections/'), ('get', '/api/providers/'), ('get', '/api/smtp/apps/'),
                             ('put', '/api/ai/apps/mon-app/'), ('post', '/api/ai/mon-app/key')):
            with self.subTest(url=url):
                self.assertRefuse(self.call(methode, url, self.service()))

    def test_app_a_ia_non_declaree_pour_l_email(self):
        self.pose(self.admin, '/api/smtp/fallback/')
        with self.settings(OAUTH_HUB_AI_APPS={'ia-admin': {'app': 'ia', 'frontend_client': 'ia'}}):
            self.assertRefuse(self.envoie(self.service('ia-admin')))

    @override_settings(OAUTH_HUB_AI_APPS={'mon-app-admin': {'app': 'mon-app', 'frontend_client': 'mon-app'}})
    def test_app_a_ia_declaree_aussi_pour_l_email(self):
        self.pose(self.admin, '/api/smtp/fallback/')
        self.assertEqual(self.envoie().status_code, 200)

    def test_limite_horaire(self):
        self.pose(self.admin, '/api/smtp/fallback/')
        with self.settings(OAUTH_HUB_MAIL_MAX_PER_HOUR=2):
            self.assertEqual([self.envoie().status_code for _ in range(3)], [200, 200, 429])
            MailLog.objects.update(at=timezone.now() - timedelta(hours=2))
            self.assertEqual(self.envoie().status_code, 200)

    def test_journal_sans_destinataire_ni_contenu(self):
        self.pose(self.admin, '/api/smtp/fallback/')
        with self.assertLogs('api', 'INFO') as journal:
            self.envoie()
        for texte in ('\n'.join(journal.output), colonnes_brutes('mail_log')):
            for interdit in ('client@exemple.org', 'Bonjour', 'Contenu', MDP):
                self.assertNotIn(interdit, texte)

    def test_trop_volumineux(self):
        self.pose(self.admin, '/api/smtp/fallback/')
        self.assertEqual(self.envoie(text='x' * (9 * 1024 * 1024)).status_code, 413)

    def test_signature_etrangere(self):
        self.assertRefuse(self.envoie(self.service(key=AUTRE_RSA)))
