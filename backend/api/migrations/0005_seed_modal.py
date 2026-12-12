"""Graine du fournisseur « clés fixes » Modal (chantier modal-ia, I1.1).

**Donnée, pas code** : aucune branche du code ne lit ce slug. Ce sont `kind`,
`runner` et `auth_scheme` qui décident de tout. Aucun identifiant n'est semé :
chaque utilisateur dépose son propre jeton de compte (D1).
"""
from django.db import migrations

MODAL = {
    'slug': 'modal',
    'display_name': 'Modal',
    'kind': 'static_keys',
    'credential_fields': ['token_id', 'token_secret'],
    'auth_scheme': 'modal-proxy',
    'endpoint_host_suffixes': ['.modal.run', '.modal.direct'],
    'runner': 'modal',
    'enabled': True,
    'notes': (
        "Jeton de compte Modal propre à chaque utilisateur (modal.com/settings/tokens). "
        "Régler la limite de dépense à 0 $ dans le tableau de bord Modal."
    ),
}


def seed(apps, schema_editor):
    Provider = apps.get_model('api', 'Provider')
    if not Provider.objects.filter(pk=MODAL['slug']).exists():
        Provider.objects.create(**MODAL)


def unseed(apps, schema_editor):
    apps.get_model('api', 'Provider').objects.filter(pk=MODAL['slug'], kind='static_keys').delete()


class Migration(migrations.Migration):
    dependencies = [('api', '0004_static_keys')]
    operations = [migrations.RunPython(seed, unseed)]
