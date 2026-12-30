import {
  afterNextRender, Component, DestroyRef, inject, Injector, OnInit, signal,
} from '@angular/core';
import { DatePipe, KeyValuePipe } from '@angular/common';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { ActivatedRoute, RouterLink } from '@angular/router';
import { Subscription, switchMap, takeWhile, timer } from 'rxjs';

import { AiApp, AiJob, AiOption, ApiService, HubError, KeyProvider } from '../../core/api.service';
import { costSentence, errorMessage, stepLabel } from '../ia-textes';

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

/**
 * Erreur affichée dans la carte d'une app : une phrase, un geste, le code brut en petit
 * (contrat modal-ia v7, § 9.1 point 4). `keysLink` : proposer « Mes clés ».
 */
export interface CardError {
  text: string;
  action: string;
  code?: string | null;
  keysLink?: boolean;
}

function cardError(code: string | null | undefined, text?: string): CardError {
  const m = errorMessage(code);
  return { text: text ?? m.text, action: m.action, code: code ?? null, keysLink: m.link === 'keys' };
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
  /** Jetons de compte déposés, par fournisseur (`GET /api/keys/`). `null` : pas encore lu. */
  keys = signal<KeyProvider[] | null>(null);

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
    this.loadKeys();
  }

  /** Lit « Mes clés » pour savoir si « Activer » a un sens. Échec ⇒ on n'empêche rien. */
  private loadKeys(): void {
    this.api.listKeys().subscribe({
      next: (list) => this.keys.set(list),
      error: () => this.keys.set(null),
    });
  }

  private keyOf(provider: string): KeyProvider | undefined {
    return this.keys()?.find(k => k.provider === provider);
  }

  /** Aucun jeton déposé pour le fournisseur de cette app (certain, pas supposé). */
  missingKey(a: AiApp): boolean {
    const k = this.keyOf(a.provider);
    return !!k && !k.credential.configured;
  }

  /** Aucun jeton déposé chez aucun fournisseur à clés : renvoi en tête de page. */
  noKeyAtAll(): boolean {
    const list = this.keys();
    return !!list && list.length > 0 && list.every(k => !k.credential.configured)
      && !this.apps().some(a => this.relayed(a));
  }

  /** Fournisseurs dont la consommation du mois a atteint le seuil du lab. */
  overBudget(): KeyProvider[] {
    return (this.keys() ?? []).filter(k => k.cost_month_usd != null && k.cap_usd != null && k.cost_month_usd >= k.cap_usd);
  }

  cost(a: AiApp): string {
    return costSentence(a.services);
  }

  // ── Fournisseur au choix ──────────────────────────────────────────────────
  /** Le fournisseur relayé choisi pour cette app ; `null` : celui de sa définition. */
  relayed(a: AiApp): AiOption | null {
    return a.choice?.options.find(o => o.provider === a.choice?.provider) ?? null;
  }

  /** Nom du fournisseur de la définition (Modal). */
  ownName(a: AiApp): string {
    return this.keyOf(a.provider)?.display_name ?? a.provider;
  }

  choose(a: AiApp, provider: string, model?: string): void {
    this.start(a.app);
    this.api.chooseAi(a.app, provider, model).subscribe({
      next: (choice) => {
        this.done(a.app);
        this.apps.update(list => list.map(x => (x.app === a.app ? { ...x, choice } : x)));
      },
      error: (err) => { this.done(a.app); this.fail(a.app, err); this.reload(); },
    });
  }

  /** Erreur de la dernière construction ou du dernier arrêt, lisible. */
  activationError(a: AiApp): CardError | null {
    const code = a.activation?.error_code;
    return a.activation?.state === 'error' || code ? cardError(code) : null;
  }

  /** L'erreur de la dernière action dans la page, sinon celle de l'activation. */
  shownError(a: AiApp): CardError | null {
    return this.cardErrors()[a.app] || (this.relayed(a) ? null : this.activationError(a));
  }

  step(step: string | null): string {
    return stepLabel(step);
  }

  /** App du lien profond `?app=`, si elle a déclaré son IA. */
  focused(): AiApp | undefined {
    const app = this.focusApp();
    return app ? this.apps().find(a => a.app === app) : undefined;
  }

  /**
   * Bandeau du lien profond (§ 9.1 point 3) : rien si l'IA est déjà prête et à jour ;
   * sinon une phrase selon l'état.
   */
  focusBanner(): string | null {
    const a = this.focused();
    if (!a) return null;
    const r = this.relayed(a);
    if (r) {
      return r.configured && !r.refused ? null
        : `L'application « ${a.title} » attend votre clé ${r.display_name} : voir ci-dessous.`;
    }
    const s = a.activation?.state;
    const t = a.title;
    if (s === 'ready' && !this.isOutdated(a)) return null;
    if (s === 'building') return `L'IA de l'application « ${t} » est en cours de construction : suivez-la ci-dessous.`;
    if (s === 'stopping') return `L'IA de l'application « ${t} » est en cours d'arrêt : attendez la fin ci-dessous, puis réactivez-la.`;
    if (this.isOutdated(a)) return `L'IA de l'application « ${t} » doit être mise à jour : cliquez « Mettre à jour » ci-dessous.`;
    if (s === 'error') return `La construction de l'IA de l'application « ${t} » a échoué : voyez l'erreur et relancez ci-dessous.`;
    return `L'application « ${t} » a besoin de l'IA : activez-la ci-dessous.`;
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

  /** « Activer » est proposé (il peut rester désactivé : voir `activateBlocked`). */
  canActivate(a: AiApp): boolean {
    return !this.inTransition(a) && (!a.activation || a.activation.state === 'error');
  }

  /** Activer / mettre à jour n'a pas de sens sans jeton de compte : bouton désactivé + renvoi. */
  activateBlocked(a: AiApp): boolean {
    return this.missingKey(a);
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
          this.notice.set(`L'IA de « ${a.title} » est déjà prête.`);
          this.reload();
        } else {
          this.notice.set(
            `Construction de l'IA de « ${a.title} » lancée dans votre compte Modal : quelques minutes, `
            + 'suivi dans sa carte. Vous pouvez quitter la page.');
          this.followJob(a.app);
          this.reload();
        }
      },
      error: (err) => { this.done(a.app); this.fail(a.app, err); },
    });
  }

  deactivate(a: AiApp): void {
    if (!confirm(
      `Désactiver l'IA de « ${a.title} » ?\n\n`
      + "L'application s'arrête dans votre compte Modal et sa clé est effacée : "
      + `« ${a.title} » ne pourra plus utiliser l'IA en votre nom. L'environnement et `
      + 'le cache des modèles sont gardés, pour une réactivation plus rapide.',
    )) return;

    this.start(a.app);
    this.api.deactivateAi(a.app).subscribe({
      next: (res) => {
        this.done(a.app);
        if (res && res.job_id) {
          this.notice.set(`Arrêt de l'IA de « ${a.title} » lancé.`);
          this.followJob(a.app);
        } else {
          this.notice.set(`L'IA de « ${a.title} » est désactivée.`);
        }
        this.reload();
      },
      error: (err) => { this.done(a.app); this.fail(a.app, err); },
    });
  }

  rotate(a: AiApp): void {
    if (!confirm(
      `Changer la clé de « ${a.title} » ?\n\n`
      + "L'ancienne clé est supprimée chez Modal : l'application obtiendra la "
      + 'nouvelle à son prochain appel.',
    )) return;

    this.start(a.app);
    this.api.rotateAi(a.app).subscribe({
      next: (res) => {
        this.done(a.app);
        this.notice.set(`Nouvelle clé pour « ${a.title} » : ${res.key_id}.`);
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
          this.setCardError(app, cardError(job.error_code));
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
        this.loadKeys();  // un job peut avoir relevé la consommation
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
    let code = body.code ?? null;
    if (!code && err.status === 404) code = 'not_found';
    let e = cardError(code);
    if (code === 'budget_reached' && body.cost_month_usd != null) {
      e = cardError(code, `${e.text} (${body.cost_month_usd.toFixed(2)} $ / ${body.cap_usd ?? '?'} $)`);
    } else if (!code) {
      e = cardError(null, err.status ? `Erreur ${err.status}.` : 'Le lab ne répond pas (réseau).');
    }
    if (code === 'not_configured') this.loadKeys();
    this.setCardError(app, e);
  }
}
