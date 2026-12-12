import {
  afterNextRender, Component, DestroyRef, inject, Injector, OnInit, signal,
} from '@angular/core';
import { DatePipe, KeyValuePipe } from '@angular/common';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { ActivatedRoute, RouterLink } from '@angular/router';
import { Subscription, switchMap, takeWhile, timer } from 'rxjs';

import { AiApp, AiJob, ApiService, HubError } from '../../core/api.service';

const POLL_MS = 3000;

/** Libellés des étapes connues d'une activation. */
const STATE_LABELS: Record<string, string> = {
  building: 'Construction en cours',
  ready: 'Prête',
  error: 'En erreur',
  outdated: 'Prête (mise à jour disponible)',
  stopping: 'Arrêt en cours',
};

const JOB_LABELS: Record<string, string> = {
  queued: 'En file d\'attente',
  running: 'En cours',
  succeeded: 'Terminé',
  failed: 'Échec',
};

/** Erreur affichée dans la carte d'une app. `keysLink` : proposer « Mes clés ». */
interface CardError {
  message: string;
  keysLink?: boolean;
}

/**
 * Page « Mes IA » — un environnement par (utilisateur, app) dans le compte
 * Modal de l'utilisateur. Activer / Mettre à jour / Désactiver / Changer la clé,
 * avec suivi du job toutes les 3 s.
 */
@Component({
  selector: 'app-ai',
  standalone: true,
  imports: [DatePipe, KeyValuePipe, RouterLink],
  templateUrl: './ai.component.html',
  styleUrls: ['../ia-commun.scss', './ai.component.scss'],
})
export class AiComponent implements OnInit {
  private api = inject(ApiService);
  private route = inject(ActivatedRoute);
  private destroyRef = inject(DestroyRef);
  private injector = inject(Injector);

  apps = signal<AiApp[]>([]);
  loading = signal(true);
  error = signal<string | null>(null);
  notice = signal<string | null>(null);

  /** App demandée par le lien profond `?app=<app>`. */
  focusApp = signal<string | null>(null);
  /** Apps dont une action est en cours d'envoi. */
  pending = signal<Record<string, boolean>>({});
  /** Dernier état connu du job, par app. */
  jobs = signal<Record<string, AiJob>>({});
  cardErrors = signal<Record<string, CardError>>({});

  private polls = new Map<string, Subscription>();
  private scrolled = false;

  ngOnInit(): void {
    this.route.queryParamMap
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe(params => {
        this.focusApp.set(params.get('app'));
        this.scrolled = false;
        this.scrollToFocus();
      });
    this.reload();
  }

  private reload(): void {
    this.loading.set(true);
    this.api.listAi().subscribe({
      next: (list) => {
        this.apps.set(list);
        this.loading.set(false);
        // Une activation en transition a un job : on le suit.
        for (const a of list) {
          const s = a.activation?.state;
          if ((s === 'building' || s === 'stopping') && !this.polls.has(a.app)) {
            this.followJob(a.app);
          }
        }
        this.scrollToFocus();
      },
      error: (err) => {
        this.loading.set(false);
        this.error.set(
          err.status === 403
            ? "Votre compte n'appartient à aucun groupe du lab : demandez à un administrateur de vous en attribuer un."
            : `Impossible de charger vos IA (${err.status ?? 'réseau'}).`,
        );
      },
    });
  }

  /** Fait défiler jusqu'à la carte du lien profond, une fois, après rendu. */
  private scrollToFocus(): void {
    const app = this.focusApp();
    if (!app || this.scrolled || !this.apps().some(a => a.app === app)) return;
    this.scrolled = true;
    afterNextRender(() => {
      document.getElementById(this.cardId(app))
        ?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }, { injector: this.injector });
  }

  cardId(app: string): string {
    return `ia-${app}`;
  }

  focusMissing(): boolean {
    const app = this.focusApp();
    return !!app && !this.loading() && !this.apps().some(a => a.app === app);
  }

  stateLabel(state: string): string {
    return STATE_LABELS[state] ?? state;
  }

  jobLabel(state: string): string {
    return JOB_LABELS[state] ?? state;
  }

  isOutdated(a: AiApp): boolean {
    return !!a.activation && (a.activation.outdated || a.activation.state === 'outdated');
  }

  /** Construction ou arrêt en cours : aucune action proposée. */
  inTransition(a: AiApp): boolean {
    const s = a.activation?.state;
    const job = this.jobs()[a.app];
    return s === 'building' || s === 'stopping'
      || (!!job && (job.state === 'queued' || job.state === 'running'));
  }

  canActivate(a: AiApp): boolean {
    return !this.inTransition(a) && (!a.activation || a.activation.state === 'error');
  }

  canUpdate(a: AiApp): boolean {
    return !this.inTransition(a) && this.isOutdated(a);
  }

  isRunning(a: AiApp): boolean {
    const s = a.activation?.state;
    return s === 'ready' || s === 'outdated';
  }

  canDeactivate(a: AiApp): boolean {
    return !this.inTransition(a) && !!a.activation
      && (this.isRunning(a) || a.activation.state === 'error');
  }

  // ── Actions ───────────────────────────────────────────────────────────────
  activate(a: AiApp): void {
    this.start(a.app);
    this.api.activateAi(a.app).subscribe({
      next: (res) => {
        this.done(a.app);
        if (res.state === 'ready') {
          this.notice.set(`L'IA de ${a.app} est déjà prête.`);
          this.reload();
        } else {
          this.notice.set(`Construction de l'IA de ${a.app} lancée.`);
          this.followJob(a.app);
          this.reload();
        }
      },
      error: (err) => { this.done(a.app); this.fail(a.app, err); },
    });
  }

  deactivate(a: AiApp): void {
    if (!confirm(
      `Désactiver l'IA de ${a.app} ?\n\n`
      + "L'application s'arrête dans votre compte Modal et sa clé est effacée : "
      + `${a.app} ne pourra plus utiliser l'IA en votre nom. L'environnement et `
      + 'le cache des modèles sont gardés, pour une réactivation plus rapide.',
    )) return;

    this.start(a.app);
    this.api.deactivateAi(a.app).subscribe({
      next: (res) => {
        this.done(a.app);
        if (res && res.job_id) {
          this.notice.set(`Arrêt de l'IA de ${a.app} lancé.`);
          this.followJob(a.app);
        } else {
          this.notice.set(`L'IA de ${a.app} est désactivée.`);
        }
        this.reload();
      },
      error: (err) => { this.done(a.app); this.fail(a.app, err); },
    });
  }

  rotate(a: AiApp): void {
    if (!confirm(
      `Changer la clé de ${a.app} ?\n\n`
      + "L'ancienne clé est supprimée chez Modal : l'application obtiendra la "
      + 'nouvelle à son prochain appel.',
    )) return;

    this.start(a.app);
    this.api.rotateAi(a.app).subscribe({
      next: (res) => {
        this.done(a.app);
        this.notice.set(`Nouvelle clé pour ${a.app} : ${res.key_id}.`);
        this.reload();
      },
      error: (err) => { this.done(a.app); this.fail(a.app, err); },
    });
  }

  /** Interroge le job toutes les 3 s tant qu'il est en file ou en cours. */
  private followJob(app: string): void {
    this.polls.get(app)?.unsubscribe();
    const sub = timer(0, POLL_MS).pipe(
      switchMap(() => this.api.getAiJob(app)),
      takeWhile(job => job.state === 'queued' || job.state === 'running', true),
      takeUntilDestroyed(this.destroyRef),
    ).subscribe({
      next: (job) => {
        this.jobs.update(m => ({ ...m, [app]: job }));
        if (job.state === 'failed') {
          this.setCardError(app, {
            message: `L'opération a échoué${job.error_code ? ` (${job.error_code})` : ''}.`,
          });
        }
      },
      error: () => {
        // 404 (aucun job) ou panne : on arrête de suivre et on relit l'état.
        this.polls.delete(app);
        this.clearJob(app);
        this.reload();
      },
      complete: () => {
        this.polls.delete(app);
        this.reload();
      },
    });
    this.polls.set(app, sub);
  }

  private clearJob(app: string): void {
    this.jobs.update(m => {
      const next = { ...m };
      delete next[app];
      return next;
    });
  }

  private start(app: string): void {
    this.error.set(null);
    this.setCardError(app, null);
    this.clearJob(app);
    this.pending.update(m => ({ ...m, [app]: true }));
  }

  private done(app: string): void {
    this.pending.update(m => ({ ...m, [app]: false }));
  }

  private setCardError(app: string, e: CardError | null): void {
    this.cardErrors.update(m => {
      const next = { ...m };
      if (e) next[app] = e; else delete next[app];
      return next;
    });
  }

  dismissCardError(app: string): void {
    this.setCardError(app, null);
  }

  private fail(app: string, err: { status?: number; error?: unknown }): void {
    const body = (err.error && typeof err.error === 'object' ? err.error : {}) as HubError;
    let e: CardError;
    switch (body.code) {
      case 'not_configured':
        e = { message: "Enregistrez d'abord votre jeton Modal.", keysLink: true };
        break;
      case 'budget_reached': {
        const cost = body.cost_month_usd != null ? body.cost_month_usd.toFixed(2) : '?';
        e = { message: `Crédit Modal du mois presque épuisé (${cost} $ / ${body.cap_usd ?? '?'} $).` };
        break;
      }
      case 'busy':
        e = { message: body.detail ?? 'Une opération est déjà en cours pour votre compte : attendez qu\'elle se termine.' };
        break;
      case 'queue_full':
        e = { message: 'File pleine, réessayez dans quelques minutes.' };
        break;
      case 'not_ready':
        e = { message: body.detail ?? "L'IA de cette application n'est pas prête." };
        break;
      default:
        if (err.status === 404) e = { message: 'Application inconnue.' };
        else e = { message: body.detail ?? `Erreur ${err.status || 'réseau'}.` };
    }
    this.setCardError(app, e);
  }
}
