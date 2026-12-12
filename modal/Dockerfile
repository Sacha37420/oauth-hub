# Image oauth-hub-modal : exécuteur Modal d'oauth-hub (interface I2, README.md).
# Contexte de build : oauth-hub/modal/.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/srv/modal \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    LAB_MODAL_ROOT=/srv/modal

RUN pip install --no-cache-dir modal==1.7.0

COPY catalogue.json /srv/modal/catalogue.json
COPY kinds/ /srv/modal/kinds/
COPY runner/ /srv/modal/runner/

# Aucun binaire setuid/setgid dans l'image : complète `no-new-privileges` et `cap_drop: ALL`
# (docker-compose.yml) — l'exécuteur ne doit jamais pouvoir regagner un privilège.
RUN find / -xdev -perm /6000 -type f -exec chmod a-s {} + 2>/dev/null || true

RUN useradd --uid 10001 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin runner \
    && chmod -R a-w /srv/modal

USER 10001
WORKDIR /srv/modal

CMD ["python", "-m", "runner.server"]
