"""Appels à la CLI `modal` en sous-processus.

Règles (README « Règles de sûreté ») :
- environnement du sous-processus construit de zéro : PATH, HOME jetable du job, LANG,
  PYTHONDONTWRITEBYTECODE, jeton du compte (MODAL_TOKEN_ID / MODAL_TOKEN_SECRET), variables LAB_*.
  Rien d'autre — en particulier jamais OAUTH_HUB_RUNNER_KEY ;
- le jeton n'est jamais un argument ;
- délai par commande (deploy 1200 s, 5400 s pour la sorte recon3d, autres 60 s) ; à l'échéance, tout le groupe de processus est tué ;
- toute sortie est filtrée avant journal, et n'est jamais rendue par l'API (seul le code
  d'erreur l'est ; l'exécuteur lit la sortie pour en tirer un résultat).
"""
import os
import re
import signal
import subprocess
import sys
import time

SECRET_MARK = "‹secret›"
_PREFIXED = re.compile(r"\b(?:ak|as|wk|ws)-[A-Za-z0-9_]+")
LOG_TAIL_LINES = 20

DEPLOY_TIMEOUT_S = 1200
# Délai de `modal deploy` propre à une sorte. `recon3d` compile COLMAP et OpenMVS avec CUDA dans le
# build de l'image (contrat atelier-3d-modal v1, I2) : 5 400 s. Les autres sortes gardent 1 200 s.
KIND_DEPLOY_TIMEOUTS_S = {"recon3d": 5400}
DEFAULT_TIMEOUT_S = 60


def scrub(text, secrets=()):
    """Remplace les jetons Modal (ak-/as-/wk-/ws-…) et les valeurs exactes données par ‹secret›."""
    if not text:
        return ""
    for s in sorted((s for s in secrets if s), key=len, reverse=True):
        text = text.replace(s, SECRET_MARK)
    return _PREFIXED.sub(SECRET_MARK, text)


class Result:
    __slots__ = ("code", "stdout", "stderr", "timed_out")

    def __init__(self, code, stdout, stderr, timed_out):
        self.code, self.stdout, self.stderr, self.timed_out = code, stdout, stderr, timed_out

    @property
    def ok(self):
        return self.code == 0 and not self.timed_out


class ModalCLI:
    """Une instance par job : porte le jeton (en mémoire) et le HOME jetable du job."""

    def __init__(self, *, token_id, token_secret, home, settings, log, job_tag):
        self._token_id = token_id
        self._token_secret = token_secret
        self.home = home
        self.settings = settings
        self._log = log
        self._tag = job_tag
        self.extra_secrets = set()   # valeurs exactes à masquer en plus (clé de proxy créée…)

    def secrets(self):
        return {self._token_id, self._token_secret, *self.extra_secrets}

    def _env(self, extra):
        env = {
            "PATH": self.settings.path,
            "HOME": self.home,
            "LANG": "C.UTF-8",
            "PYTHONDONTWRITEBYTECODE": "1",
            "MODAL_TOKEN_ID": self._token_id,
            "MODAL_TOKEN_SECRET": self._token_secret,
        }
        for k, v in (extra or {}).items():
            if not k.startswith("LAB_"):
                raise ValueError("seules des variables LAB_* peuvent être ajoutées")
            env[k] = v
        return env

    def modal(self, args, *, op, step, timeout=None, extra_env=None, quiet=False):
        return self._run([self.settings.modal_bin, *args], op=op, step=step,
                         timeout=timeout or self.settings.default_timeout, extra_env=extra_env,
                         shown=["modal", *args], quiet=quiet)

    def python(self, script, *, op, step, timeout=None, extra_env=None):
        return self._run([self.settings.python_bin, script], op=op, step=step,
                         timeout=timeout or self.settings.default_timeout, extra_env=extra_env,
                         shown=["python", os.path.basename(script)])

    def _run(self, argv, *, op, step, timeout, extra_env, shown, quiet=False):
        timed_out = False
        try:
            proc = subprocess.Popen(
                argv, env=self._env(extra_env), cwd=self.home, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
                close_fds=True,
            )
        except OSError as exc:
            self.log_step(op, step, shown, None, f"lancement impossible ({type(exc).__name__})")
            return Result(127, "", "", False)
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_group(proc)
            out, err = proc.communicate()
        code = proc.returncode
        stdout = out.decode("utf-8", "replace")
        stderr = err.decode("utf-8", "replace")
        tail = "\n".join((stdout + "\n" + stderr).strip().splitlines()[-LOG_TAIL_LINES:])
        # `quiet` : journaux d'un conteneur de l'utilisateur, jamais recopiés dans les nôtres.
        self.log_step(op, step, shown, "timeout" if timed_out else code, "" if quiet else tail)
        return Result(code, stdout, stderr, timed_out)

    def log_step(self, op, step, shown, code, tail=""):
        secrets = self.secrets()
        cmd = scrub(" ".join(shown), secrets)
        line = f"modal-runner job={self._tag} op={op} step={step} cmd=\"{cmd}\" exit={code}"
        lines = [line] + [f"  | {scrub(l, secrets)}" for l in (tail or "").splitlines() if l.strip()]
        self._log("\n".join(lines))


def _kill_group(proc):
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(proc.pid, sig)
        except (ProcessLookupError, PermissionError):
            return
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                return
            time.sleep(0.05)


class Settings:
    """Réglages de l'exécuteur (lus de l'environnement par server.main, injectables en test)."""

    def __init__(self, *, root=None, modal_bin=None, python_bin=None, path=None,
                 deploy_timeout=DEPLOY_TIMEOUT_S, default_timeout=DEFAULT_TIMEOUT_S,
                 kind_deploy_timeouts=None,
                 tmp_dir=None, finished_ttl=15 * 60, max_queued=4):
        self.root = root or os.environ.get("LAB_MODAL_ROOT", "/srv/modal")
        self.modal_bin = modal_bin or os.environ.get("LAB_MODAL_BIN", "modal")
        self.python_bin = python_bin or os.environ.get("LAB_MODAL_PYTHON", sys.executable)
        self.path = path or os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin")
        self.deploy_timeout = deploy_timeout
        self.kind_deploy_timeouts = dict(KIND_DEPLOY_TIMEOUTS_S if kind_deploy_timeouts is None
                                         else kind_deploy_timeouts)
        self.default_timeout = default_timeout
        self.tmp_dir = tmp_dir or "/tmp"
        self.finished_ttl = finished_ttl
        self.max_queued = max_queued

    def deploy_timeout_for(self, kind):
        """Délai de `modal deploy` pour un service de cette sorte."""
        return self.kind_deploy_timeouts.get(kind, self.deploy_timeout)
