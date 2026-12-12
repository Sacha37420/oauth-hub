FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
# Catalogue fermé des modèles (oauth-hub/modal/catalogue.json, contexte `modal` du compose,
# chantier modal-ia I1.4). Hors de /app : le banc de test monte le code par-dessus /app.
COPY --from=modal catalogue.json /srv/modal/catalogue.json
EXPOSE 8000
# gunicorn et non runserver (serveur de développement). Réglages et raisons :
# gunicorn.conf.py.
CMD ["sh", "-c", "python manage.py migrate --no-input && exec gunicorn -c gunicorn.conf.py config.wsgi:application"]
