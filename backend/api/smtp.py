"""Comptes d'envoi (SMTP) : validation d'un compte et envoi d'un message.

Repris de `lab-mcp/labmcp/smtp.py` (contrat I10), dont les règles restent les mêmes :

  • le mot de passe est en ÉCRITURE SEULE : il ne sort de la base que pour la commande AUTH ;
  • aucune exception de `smtplib` n'est rendue ni journalisée telle quelle : `_failure()` n'en garde
    que le code et le texte du serveur, puis `_scrub()` y efface toute forme du secret ;
  • on ne parle qu'à un serveur joignable par INTERNET : ce conteneur est sur sso-net et dev-net,
    un « serveur SMTP » nommé `keycloak` ou `postgres` ferait de lui une sonde du réseau interne.
    L'hôte est résolu une fois, et la connexion va à l'adresse contrôlée.
"""
from __future__ import annotations

import base64
import ipaddress
import re
import smtplib
import socket
import ssl
import time
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

SECURITIES = ('starttls', 'ssl', 'none')
HOST_RE = re.compile(r'^(?=.{1,253}$)[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?'
                     r'(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$')
EMAIL_RE = re.compile(r'^[^\s<>@"\',;:()\[\]\\]{1,64}@[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$')
MIME_RE = re.compile(r'^[a-z0-9][a-z0-9.+-]{0,63}/[a-z0-9][a-z0-9.+-]{0,99}$')
FIELDS = ('host', 'port', 'security', 'username', 'password', 'from_email')
# Changer l'un de ces champs en gardant le mot de passe l'enverrait à un autre serveur
# (ou en clair) : la personne qui modifie doit alors le ressaisir.
PASSWORD_BOUND = ('host', 'port', 'security', 'username')

MAX_RECIPIENTS = 20
MAX_SUBJECT = 200
MAX_BODY = 200_000
MAX_ATTACHMENTS = 5
MAX_ATTACHMENTS_BYTES = 5 * 1024 * 1024
DEADLINE_S = 60
STEP_S = 20


class Invalid(ValueError):
    """Saisie refusée. `field` dit laquelle ; le message ne reprend jamais une valeur fournie."""

    def __init__(self, field: str, detail: str) -> None:
        super().__init__(detail)
        self.field, self.detail = field, detail


class SendError(Exception):
    """L'email n'est pas parti. `detail` : ce que le serveur a répondu, sans secret."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


def line(value: object, field: str, limit: int, *, empty: bool = False) -> str:
    if not isinstance(value, str) or len(value) > limit or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise Invalid(field, f'{field} : texte sur une ligne, {limit} caractères au plus.')
    if not empty and not value.strip():
        raise Invalid(field, f'{field} : obligatoire.')
    return value


def address(value: object, field: str) -> str:
    out = line(value, field, 320).strip()
    if not EMAIL_RE.fullmatch(out) or not out.isascii():
        raise Invalid(field, f'{field} : adresse email attendue.')
    return out


# ── Compte d'envoi ────────────────────────────────────────────────────────────

def validate(data: object, current: dict | None = None) -> dict:
    """Le compte complet : les champs fournis, complétés par le compte enregistré (`current`)."""
    if not isinstance(data, dict):
        raise Invalid('', 'Corps attendu : un objet JSON.')
    if set(data) - set(FIELDS):
        raise Invalid('', 'Champ inconnu.')
    out = dict(current or {'username': '', 'password': ''})
    for field in ('host', 'port', 'security', 'from_email'):
        if field not in data and field not in out:
            raise Invalid(field, f'{field} : obligatoire.')
    if 'host' in data:
        host = line(data['host'], 'host', 253).strip().rstrip('.').lower()
        if not HOST_RE.fullmatch(host):
            raise Invalid('host', "host : nom d'hôte attendu (ex. smtp.gmail.com).")
        out['host'] = host
    if 'port' in data:
        port = data['port']
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise Invalid('port', 'port : entier de 1 à 65535.')
        out['port'] = port
    if 'security' in data:
        if data['security'] not in SECURITIES:
            raise Invalid('security', 'security : « starttls », « ssl » ou « none ».')
        out['security'] = data['security']
    if 'from_email' in data:
        out['from_email'] = address(data['from_email'], 'from_email')
    # smtplib encode les identifiants en ASCII et lèverait UnicodeEncodeError sur un accent.
    if 'username' in data:
        out['username'] = line(data['username'], 'username', 254, empty=True).strip()
    new_password = data.get('password')
    if new_password is not None:
        line(new_password, 'password', 1024, empty=True)
    if new_password:
        out['password'] = new_password
    elif out['password'] and current and any(out[f] != current[f] for f in PASSWORD_BOUND):
        if out['username']:
            raise Invalid('password', 'password : à ressaisir quand le serveur ou l’identifiant change.')
        out['password'] = ''
    for field in ('username', 'password'):
        if not out[field].isascii():
            raise Invalid(field, f'{field} : caractères ASCII seulement (pas d’accent).')
    if out['security'] == 'none' and (out['username'] or out['password']):
        raise Invalid('security', 'security « none » : refusé avec un identifiant, il partirait en clair.')
    if bool(out['username']) != bool(out['password']):
        missing = 'password' if out['username'] else 'username'
        raise Invalid(missing, f'{missing} : obligatoire (identifiant et mot de passe vont ensemble).')
    return out


# ── Message ───────────────────────────────────────────────────────────────────

def read_message(data: object) -> dict:
    """Valide le corps de `POST /api/mail/send`."""
    if not isinstance(data, dict):
        raise Invalid('', 'Corps attendu : un objet JSON.')
    if set(data) - {'to', 'subject', 'text', 'html', 'from_name', 'reply_to', 'attachments'}:
        raise Invalid('', 'Champ inconnu.')
    to = data.get('to')
    if not isinstance(to, list) or not 1 <= len(to) <= MAX_RECIPIENTS:
        raise Invalid('to', f'to : liste de 1 à {MAX_RECIPIENTS} adresses.')
    out = {
        'to': list(dict.fromkeys(address(a, 'to') for a in to)),
        'subject': line(data.get('subject'), 'subject', MAX_SUBJECT).strip(),
        'from_name': line(data.get('from_name') or '', 'from_name', 80, empty=True).strip(),
        'reply_to': address(data['reply_to'], 'reply_to') if data.get('reply_to') else '',
        'attachments': [],
    }
    for field in ('text', 'html'):
        body = data.get(field) or ''
        if not isinstance(body, str) or len(body) > MAX_BODY or '\0' in body:
            raise Invalid(field, f'{field} : texte de {MAX_BODY} caractères au plus.')
        out[field] = body
    if not out['text'].strip():
        raise Invalid('text', 'text : obligatoire (html le complète, il ne le remplace pas).')
    items = data.get('attachments') or []
    if not isinstance(items, list) or len(items) > MAX_ATTACHMENTS:
        raise Invalid('attachments', f'attachments : {MAX_ATTACHMENTS} pièces jointes au plus.')
    total = 0
    for item in items:
        if not isinstance(item, dict) or set(item) != {'name', 'type', 'content'}:
            raise Invalid('attachments', 'attachments : {name, type, content} attendus.')
        name = line(item['name'], 'attachments', 150).strip()
        if not isinstance(item['type'], str) or not MIME_RE.fullmatch(item['type']):
            raise Invalid('attachments', 'attachments : type MIME invalide.')
        # Un message ou un multipart joint se transmettrait mal : `add_attachment` les traite à part.
        if item['type'].split('/')[0] in ('message', 'multipart'):
            raise Invalid('attachments', 'attachments : type MIME non accepté.')
        try:
            content = base64.b64decode(item['content'], validate=True)
        except (TypeError, ValueError):
            raise Invalid('attachments', 'attachments : content en base64 attendu.') from None
        total += len(content)
        if total > MAX_ATTACHMENTS_BYTES:
            raise Invalid('attachments', 'attachments : 5 Mo au plus au total.')
        out['attachments'].append((name, item['type'], content))
    return out


def build(account: dict, message: dict) -> EmailMessage:
    mail = EmailMessage()
    mail['From'] = formataddr((message.get('from_name') or '', account['from_email']))
    mail['To'] = ', '.join(message['to'])
    mail['Subject'] = message['subject']
    if message.get('reply_to'):
        mail['Reply-To'] = message['reply_to']
    mail['Date'] = formatdate(localtime=False)
    mail['Message-ID'] = make_msgid(domain=account['from_email'].rsplit('@', 1)[1])
    mail.set_content(message['text'])
    if message.get('html'):
        mail.add_alternative(message['html'], subtype='html')
    for name, mime, content in message.get('attachments') or []:
        main, sub = mime.split('/', 1)
        mail.add_attachment(content, maintype=main, subtype=sub, filename=name)
    return mail


# ── Envoi ─────────────────────────────────────────────────────────────────────

def _public_address(host: str, port: int) -> str:
    """Résout l'hôte UNE fois et rend une adresse publique, ou refuse."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        raise SendError('serveur SMTP introuvable : vérifiez son nom') from None
    for info in sorted(infos, key=lambda i: i[0] != socket.AF_INET):
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_global and not ip.is_multicast:
            return info[4][0]
    raise SendError('ce serveur désigne une adresse interne : seul un serveur joignable par Internet est accepté')


def _scrub(text: str, account: dict) -> str:
    password, user = account.get('password') or '', account.get('username') or ''
    if password:
        forms = {password, base64.b64encode(password.encode()).decode(),
                 base64.b64encode(f'\0{user}\0{password}'.encode()).decode()}
        for form in sorted(forms, key=len, reverse=True):
            text = text.replace(form, '***')
    text = re.sub(r'(?i)\bAUTH\s+(PLAIN|LOGIN|CRAM-MD5|XOAUTH2)\s+\S+', r'AUTH \1 ***', text)
    return re.sub(r'\s+', ' ', text).strip()[:400]


def _failure(exc: Exception, account: dict, stage: str) -> SendError:
    def said(code: object, msg: object) -> str:
        return f"{code} {msg.decode('utf-8', 'replace') if isinstance(msg, bytes) else msg}"

    if isinstance(exc, smtplib.SMTPAuthenticationError):
        detail = 'identifiant ou mot de passe refusé par le serveur : ' + said(exc.smtp_code, exc.smtp_error)
    elif isinstance(exc, smtplib.SMTPRecipientsRefused):
        code, msg = next(iter(exc.recipients.values()), (0, b''))
        detail = 'destinataire refusé par le serveur : ' + said(code, msg)
    elif isinstance(exc, smtplib.SMTPSenderRefused):
        detail = 'adresse d’expéditeur refusée par le serveur : ' + said(exc.smtp_code, exc.smtp_error)
    elif isinstance(exc, smtplib.SMTPResponseException):
        detail = f'refus du serveur ({stage}) : ' + said(exc.smtp_code, exc.smtp_error)
    elif isinstance(exc, smtplib.SMTPServerDisconnected):
        # Gmail coupe ainsi la connexion quand le mot de passe d'application est périmé.
        detail = f'le serveur a fermé la connexion ({stage}) : ' + (
            'mot de passe probablement périmé' if stage == 'authentification'
            else 'vérifiez le port et la sécurité')
    elif isinstance(exc, ssl.SSLCertVerificationError):
        detail = 'certificat du serveur refusé'
    elif isinstance(exc, (ssl.SSLError, smtplib.SMTPNotSupportedError)):
        detail = f'le serveur n’accepte pas ce réglage ({stage}) : vérifiez le port et la sécurité'
    elif isinstance(exc, TimeoutError):
        detail = f'le serveur ne répond pas ({stage})'
    elif isinstance(exc, OSError):
        detail = f'connexion impossible ({stage})'
    else:
        detail = f'échec de l’envoi ({stage}) : {type(exc).__name__}'
    return SendError(_scrub(detail, account))


def send(account: dict, message: dict) -> list[str]:
    """Envoie, ou lève `SendError`. Rend les destinataires refusés quand d'autres ont été acceptés."""
    host, port, security = account['host'], account['port'], account['security']
    target = _public_address(host, port)
    deadline = time.monotonic() + DEADLINE_S

    def left() -> float:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        return min(remaining, STEP_S)

    class _Pinned:
        """Connexion à l'adresse déjà contrôlée ; le NOM reste celui du compte pour le certificat."""

        def _get_socket(self, _host, port_, timeout):
            sock = socket.create_connection((target, port_), timeout)
            if isinstance(self, smtplib.SMTP_SSL):
                sock = self.context.wrap_socket(sock, server_hostname=host)
            return sock

    class Plain(_Pinned, smtplib.SMTP):
        pass

    class Tls(_Pinned, smtplib.SMTP_SSL):
        pass

    context = ssl.create_default_context()
    stage, client = 'connexion', None
    try:
        mail = build(account, message)
        client = (Tls(host, port, timeout=left(), context=context) if security == 'ssl'
                  else Plain(host, port, timeout=left()))
        client.ehlo()
        if security == 'starttls':
            stage = 'STARTTLS'
            client.sock.settimeout(left())
            client.starttls(context=context)
            client.ehlo()
        if account.get('username'):
            stage = 'authentification'
            client.sock.settimeout(left())
            client.login(account['username'], account['password'])
        stage = 'envoi'
        client.sock.settimeout(left())
        return list(client.send_message(mail, from_addr=account['from_email'], to_addrs=message['to']))
    except Exception as exc:  # rien de smtplib ne remonte tel quel
        raise _failure(exc, account, stage) from None
    finally:
        if client is not None:
            client.close()
