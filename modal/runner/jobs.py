"""File de jobs : un job à la fois, au plus 4 en attente en plus de celui qui tourne.

Le jeton du compte Modal n'existe que dans `Job.payload` en mémoire ; il en est retiré dès que le job
est terminé ou oublié. Un job terminé est oublié 15 min après sa fin (ou tout de suite par DELETE).
"""
import secrets
import shutil
import tempfile
import threading
import time
import traceback
from collections import deque

from .modalcli import ModalCLI, scrub
from .ops import OPS, Ctx, JobFailed


class QueueFull(Exception):
    pass


class Job:
    def __init__(self, op, payload):
        self.job_id = secrets.token_hex(16)
        self.op = op
        self.payload = payload          # contient le jeton : jamais rendu, vidé à la fin
        self.state = "queued"
        self.step = None
        self.result = None
        self.error_code = None
        self.finished_at = None
        tok = payload.get("token") or {}
        self.secrets = {tok.get("token_id"), tok.get("token_secret")} - {None}

    def public(self):
        return {"job_id": self.job_id, "op": self.op, "state": self.state, "step": self.step,
                "result": self.result, "error_code": self.error_code}


class JobQueue:
    def __init__(self, settings, catalogue, log):
        self.settings = settings
        self.catalogue = catalogue
        self.log = log
        self._lock = threading.Lock()
        self._cv = threading.Condition(self._lock)
        self._jobs = {}
        self._pending = deque()
        self._running = None
        self._stop = False
        self._thread = threading.Thread(target=self._worker, name="modal-jobs", daemon=True)
        self._thread.start()

    # -------------------------------------------------------------- API utilisée par le serveur
    def submit(self, op, payload):
        with self._cv:
            self._purge_locked()
            # 1 qui tourne + max_queued en attente (compté sans dépendre du moment où le worker
            # prend le premier job).
            unfinished = len(self._pending) + (1 if self._running is not None else 0)
            if unfinished >= self.settings.max_queued + 1:
                raise QueueFull()
            job = Job(op, payload)
            self._jobs[job.job_id] = job
            self._pending.append(job)
            self._cv.notify_all()
            return job.job_id

    def get(self, job_id):
        with self._lock:
            self._purge_locked()
            job = self._jobs.get(job_id)
            return job.public() if job else None

    def delete(self, job_id):
        with self._lock:
            job = self._jobs.pop(job_id, None)
            if job is None:
                return False
            if job in self._pending:
                self._pending.remove(job)
            if job is not self._running:
                job.payload = None
            job.result = None
            return True

    def stop(self):
        with self._cv:
            self._stop = True
            self._cv.notify_all()

    # -------------------------------------------------------------- interne
    def _purge_locked(self):
        now = time.monotonic()
        ttl = self.settings.finished_ttl
        for jid in [j for j, job in self._jobs.items()
                    if job.finished_at is not None and now - job.finished_at >= ttl]:
            del self._jobs[jid]

    def _worker(self):
        while True:
            with self._cv:
                while not self._pending and not self._stop:
                    # Réveil périodique pour oublier les jobs expirés même sans requête.
                    self._cv.wait(timeout=30)
                    self._purge_locked()
                if self._stop:
                    return
                job = self._pending.popleft()
                self._running = job
                job.state = "running"
            try:
                self._run(job)
            finally:
                with self._lock:
                    self._running = None

    def _run(self, job):
        result, error = None, None
        home = tempfile.mkdtemp(prefix="modal-home-", dir=self.settings.tmp_dir)
        try:
            tok = job.payload["token"]
            cli = ModalCLI(token_id=tok["token_id"], token_secret=tok["token_secret"], home=home,
                           settings=self.settings, log=self.log, job_tag=job.job_id[:8])
            ctx = Ctx(job, cli, self.catalogue, self.settings)
            result = OPS[job.op](ctx)
        except JobFailed as exc:
            error = exc.code
        except Exception as exc:  # jamais le message : il peut porter une valeur
            error = "internal"
            frames = traceback.extract_tb(exc.__traceback__)
            where = f"{frames[-1].filename.rsplit('/', 1)[-1]}:{frames[-1].lineno}" if frames else "?"
            self.log(scrub(f"modal-runner job={job.job_id[:8]} op={job.op} step={job.step} "
                           f"erreur interne {type(exc).__name__} à {where}", job.secrets))
        finally:
            shutil.rmtree(home, ignore_errors=True)
        with self._lock:
            job.payload = None
            if error is None:
                job.state, job.result = "succeeded", result
            else:
                job.state, job.error_code = "failed", error
            job.finished_at = time.monotonic()
        self.log(f"modal-runner job={job.job_id[:8]} op={job.op} fin state={job.state} "
                 f"error_code={job.error_code}")
