"""Graine du site « GitHub (sites publics) » — chantier pro-domicile-pages.

Seconde application OAuth GitHub, à portée réduite : `public_repo` ne donne
accès qu'aux dépôts publics (pro-domicile y publie les sites de ses
utilisateurs sur GitHub Pages). La fiche `github` (portée `repo`, dépôts privés
compris) reste celle du moteur et des espaces de travail : ne pas les fusionner.

Aucun identifiant semé : `client_id` et `client_secret` restent vides, la fiche
apparaît « à configurer » jusqu'à la saisie dans l'interface.
"""
from django.db import migrations

ENTRY = {
    'slug': 'github-pages',
    'display_name': 'GitHub (sites publics)',
    'authorization_url': 'https://github.com/login/oauth/authorize',
    'token_url': 'https://github.com/login/oauth/access_token',
    'default_scopes': 'read:user public_repo',
    'scope_separator': ' ',
    'use_pkce': False,  # les OAuth Apps GitHub n'acceptent pas PKCE
    'account_url': 'https://api.github.com/user',
    'account_label_field': 'login',
    'notes': (
        "Seconde OAuth App GitHub (https://github.com/settings/developers → OAuth Apps → "
        "New OAuth App), distincte de la fiche « github » : portée public_repo seulement, "
        "dépôts publics. L'« Authorization callback URL » doit être exactement l'URI de "
        "rappel affichée en haut de cette fiche (…/callback/github-pages/). Utilisée par "
        "pro-domicile pour publier les sites sur GitHub Pages."
    ),
}


def seed(apps, schema_editor):
    apps.get_model('api', 'Provider').objects.get_or_create(slug=ENTRY['slug'], defaults=ENTRY)


def unseed(apps, schema_editor):
    apps.get_model('api', 'Provider').objects.filter(
        slug=ENTRY['slug'], client_id='', client_secret_encrypted='',
    ).delete()


class Migration(migrations.Migration):
    dependencies = [('api', '0005_seed_modal')]
    operations = [migrations.RunPython(seed, unseed)]
