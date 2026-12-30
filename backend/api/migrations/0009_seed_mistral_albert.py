"""Graine des fournisseurs relayés : Mistral et Albert (DINUM).

**Donnée, pas code** : le relais ne lit que `api_base`, `chat_models` et `credential_fields`.
"""
from django.db import migrations

COMMON = {'kind': 'static_keys', 'credential_fields': ['api_key'], 'auth_scheme': 'lab-relay', 'enabled': True}
PROVIDERS = [
    {
        'slug': 'mistral', 'display_name': 'Mistral', 'api_base': 'https://api.mistral.ai/v1',
        'chat_models': [
            {'id': 'mistral-medium-latest', 'label': 'Medium — conseillé'},
            {'id': 'mistral-small-latest', 'label': 'Small — plus rapide, moins cher'},
            {'id': 'mistral-large-latest', 'label': 'Large'},
        ],
        'notes': "Clé d'API propre à chaque utilisateur (console.mistral.ai), facturée par Mistral.",
    },
    {
        'slug': 'albert', 'display_name': 'Albert', 'api_base': 'https://albert.api.etalab.gouv.fr/v1',
        'chat_models': [
            {'id': 'openweight-large', 'label': 'Large — conseillé'},
            {'id': 'openweight-medium', 'label': 'Medium'},
            {'id': 'openweight-small', 'label': 'Small — plus rapide'},
        ],
        'notes': "API de la DINUM, réservée aux agents publics (accès par ProConnect).",
    },
]


def seed(apps, schema_editor):
    Provider = apps.get_model('api', 'Provider')
    for row in PROVIDERS:
        Provider.objects.get_or_create(pk=row['slug'], defaults={**COMMON, **row})


def unseed(apps, schema_editor):
    apps.get_model('api', 'Provider').objects.filter(
        pk__in=[p['slug'] for p in PROVIDERS], kind='static_keys').delete()


class Migration(migrations.Migration):
    dependencies = [('api', '0008_ia_au_choix')]
    operations = [migrations.RunPython(seed, unseed)]
