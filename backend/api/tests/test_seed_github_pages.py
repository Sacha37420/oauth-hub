"""Graine 0006 : fiche « github-pages » distincte de « github », sans identifiant."""
from importlib import import_module

from django.apps import apps as django_apps
from django.test import TestCase

from api.models import Provider


class GraineGithubPagesTests(TestCase):
    def setUp(self):
        Provider.objects.filter(slug='github-pages').delete()
        self.mig = import_module('api.migrations.0006_seed_github_pages')

    def test_portee_publique_sans_identifiant(self):
        self.mig.seed(django_apps, None)
        p = Provider.objects.get(slug='github-pages')
        self.assertEqual(p.default_scopes, 'read:user public_repo')
        self.assertEqual(p.client_id, '')
        self.assertFalse(p.is_configured)
        self.assertFalse(p.use_pkce)

    def test_rejouee_n_ecrase_rien(self):
        self.mig.seed(django_apps, None)
        Provider.objects.filter(slug='github-pages').update(display_name='Ajusté')
        self.mig.seed(django_apps, None)
        self.assertEqual(Provider.objects.get(slug='github-pages').display_name, 'Ajusté')

    def test_retrait_garde_une_fiche_configuree(self):
        self.mig.seed(django_apps, None)
        Provider.objects.filter(slug='github-pages').update(client_id='abc')
        self.mig.unseed(django_apps, None)
        self.assertTrue(Provider.objects.filter(slug='github-pages').exists())
