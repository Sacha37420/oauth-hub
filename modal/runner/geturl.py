"""Imprime l'URL du serveur d'un service déployé.

Lancé en sous-processus par l'exécuteur (jamais importé par lui) : le jeton du compte arrive par
MODAL_TOKEN_ID / MODAL_TOKEN_SECRET, l'app et l'environnement par LAB_SERVICE / LAB_ENV. Aucun
argument. Les gabarits déclarent leur serveur sous le nom de classe « Server ».
Code 0 et une ligne (l'URL) si elle existe ; code 3 sans rien imprimer sinon.
"""
import os
import sys


def main():
    import modal

    service = os.environ["LAB_SERVICE"]
    env = os.environ["LAB_ENV"]
    url = modal.Server.from_name(service, "Server", environment_name=env).get_url()
    if not url:
        return 3
    print(url)
    return 0


if __name__ == "__main__":
    sys.exit(main())
