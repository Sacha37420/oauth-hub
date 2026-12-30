import { Component, inject, OnInit, signal } from '@angular/core';
import { DatePipe, DecimalPipe } from '@angular/common';
import { FormsModule } from '@angular/forms';

import { RouterLink } from '@angular/router';

import { ApiService, HubError, KeyProvider } from '../../core/api.service';
import { errorMessage, KEY_HELP, MODAL_LINKS } from '../ia-textes';

/** Libellés lisibles des champs connus ; un champ inconnu s'affiche sous son nom. */
const FIELD_LABELS: Record<string, string> = {
  api_key: "Clé d'API",
  token_id: 'Token ID (commence par « ak- »)',
  token_secret: 'Token Secret (commence par « as- »)',
};

/**
 * Un identifiant se lit en clair pour vérifier la copie ; tout autre champ (secret) est masqué.
 * Règle sur le nom du champ, pas sur le fournisseur.
 */
function isVisibleField(field: string): boolean {
  return field.endsWith('_id');
}

/**
 * Page « Mes clés » — jetons des fournisseurs à clés fixes (Modal).
 *
 * Écriture seule : l'API ne rend jamais le secret, donc rien n'est relu ni
 * pré-rempli, et les champs sont vidés dès la réponse (succès ou échec).
 */
@Component({
  selector: 'app-keys',
  standalone: true,
  imports: [DatePipe, DecimalPipe, FormsModule, RouterLink],
  templateUrl: './keys.component.html',
  styleUrls: ['../ia-commun.scss', './keys.component.scss'],
})
export class KeysComponent implements OnInit {
  private api = inject(ApiService);

  readonly links = MODAL_LINKS;
  readonly keyHelp = KEY_HELP;

  providers = signal<KeyProvider[]>([]);
  loading = signal(true);
  error = signal<string | null>(null);
  notice = signal<string | null>(null);

  /** Fournisseur dont la vérification chez le fournisseur est en cours. */
  saving = signal<string>('');
  /** Message d'erreur par fournisseur (affiché dans sa carte). */
  cardError = signal<Record<string, string>>({});
  /** Erreur de champ : `{slug: {champ: message}}`. */
  fieldError = signal<Record<string, Record<string, string>>>({});

  /** Saisies en cours, par fournisseur. Jamais pré-remplies. */
  drafts: Record<string, Record<string, string>> = {};

  ngOnInit(): void {
    this.reload();
  }

  private reload(): void {
    this.loading.set(true);
    this.api.listKeys().subscribe({
      next: (list) => {
        for (const p of list) {
          if (!this.drafts[p.provider]) this.drafts[p.provider] = this.emptyDraft(p);
        }
        // Modal d'abord : c'est le seul que toutes les applications à IA acceptent.
        this.providers.set([...list].sort((a, b) => Number(this.tracksCost(b)) - Number(this.tracksCost(a))));
        this.loading.set(false);
      },
      error: (err) => {
        this.loading.set(false);
        this.error.set(
          err.status === 403
            ? "Votre compte n'appartient à aucun groupe du lab : demandez à un administrateur de vous en attribuer un."
            : `Impossible de charger vos clés (${err.status ?? 'réseau'}).`,
        );
      },
    });
  }

  private emptyDraft(p: KeyProvider): Record<string, string> {
    const d: Record<string, string> = { label: '' };
    for (const f of p.credential_fields) d[f] = '';
    return d;
  }

  fieldLabel(field: string): string {
    return FIELD_LABELS[field] ?? field;
  }

  fieldType(field: string): 'text' | 'password' {
    return isVisibleField(field) ? 'text' : 'password';
  }

  /** Le pas-à-pas Modal s'affiche pour un fournisseur de slug `modal` (les liens sont les siens). */
  hasModalGuide(p: KeyProvider): boolean {
    return p.provider === 'modal';
  }

  canSave(p: KeyProvider): boolean {
    const d = this.drafts[p.provider];
    return !!d && p.credential_fields.every(f => (d[f] ?? '').trim() !== '');
  }

  save(p: KeyProvider): void {
    const d = this.drafts[p.provider];
    if (!d || !this.canSave(p) || this.saving()) return;

    const body: Record<string, string> = {};
    for (const f of p.credential_fields) body[f] = d[f].trim();
    if ((d['label'] ?? '').trim()) body['label'] = d['label'].trim();

    this.saving.set(p.provider);
    this.error.set(null);
    this.setCardError(p.provider, null);
    this.fieldError.update(m => ({ ...m, [p.provider]: {} }));

    this.api.putCredential(p.provider, body).subscribe({
      next: () => {
        this.saving.set('');
        this.drafts[p.provider] = this.emptyDraft(p);
        this.notice.set(
          `${this.word(p)} ${p.display_name} : enregistrement fait et vérifié. Étape suivante : `
          + (this.tracksCost(p) ? "activez l'IA de vos applications" : `choisissez ${p.display_name}`)
          + ' dans « Mes IA ».');
        this.reload();
      },
      error: (err) => {
        this.saving.set('');
        // Les secrets saisis ne restent pas dans la page après un refus.
        this.drafts[p.provider] = { ...this.emptyDraft(p), label: d['label'] ?? '' };
        const body = (err.error ?? {}) as HubError;
        if (err.status === 400 && body.code === 'invalid' && body.field) {
          this.fieldError.update(m => ({
            ...m,
            [p.provider]: { [body.field as string]: body.detail ?? 'Valeur refusée.' },
          }));
        } else if (body.code === 'credential_refused') {
          this.setCardError(p.provider,
            p.credential_fields.length === 1
              ? `${p.display_name} refuse cette clé : vérifiez qu'elle est recopiée en entier. Rien n'a été enregistré.`
              : `${p.display_name} refuse ce jeton : vérifiez que les deux champs sont recopiés en entier `
            + "(le Token Secret ne s'affiche qu'une fois chez Modal : sinon, créez-en un nouveau). "
            + "Rien n'a été enregistré.");
        } else if (body.code && body.code !== 'invalid') {
          const m = errorMessage(body.code);
          this.setCardError(p.provider, `${m.text} ${m.action}`);
        } else {
          this.setCardError(p.provider, this.message(err));
        }
      },
    });
  }

  remove(p: KeyProvider): void {
    if (!confirm(
      `Retirer votre jeton ${p.display_name} ?\n\n`
      + (this.tracksCost(p)
        ? 'Vos IA déjà activées restent en place, mais plus aucune ne pourra être construite ni mise à jour. '
        : `Les applications pour lesquelles vous avez choisi ${p.display_name} n'auront plus d'IA. `)
      + "Pensez aussi à révoquer le jeton chez "
      + `${p.display_name} si vous ne vous en servez plus.`,
    )) return;

    this.setCardError(p.provider, null);
    this.api.deleteCredential(p.provider).subscribe({
      next: () => {
        this.notice.set(`Jeton ${p.display_name} retiré.`);
        this.reload();
      },
      error: (err) => this.setCardError(p.provider, this.message(err)),
    });
  }

  /** « Clé » pour une clé d'API seule, « Jeton » pour un identifiant et un secret. */
  word(p: KeyProvider): string {
    return p.credential_fields.length === 1 ? 'Clé' : 'Jeton';
  }

  /** Le lab mesure la dépense de ce fournisseur (Modal) ; sinon rien n'est affiché. */
  tracksCost(p: KeyProvider): boolean {
    return p.cap_usd != null;
  }

  /** Part du crédit consommée, bornée à 100 %. */
  usedPct(p: KeyProvider): number {
    if (p.cost_month_usd == null || !p.credit_usd) return 0;
    return Math.min(100, Math.max(0, (p.cost_month_usd / p.credit_usd) * 100));
  }

  capPct(p: KeyProvider): number {
    if (!p.credit_usd || p.cap_usd == null) return 100;
    return Math.min(100, Math.max(0, (p.cap_usd / p.credit_usd) * 100));
  }

  overCap(p: KeyProvider): boolean {
    return p.cost_month_usd != null && p.cap_usd != null && p.cost_month_usd >= p.cap_usd;
  }

  private setCardError(slug: string, msg: string | null): void {
    this.cardError.update(m => {
      const next = { ...m };
      if (msg) next[slug] = msg; else delete next[slug];
      return next;
    });
  }

  /** `{detail, code}` d'oauth-hub, sinon message générique par statut. */
  private message(err: { status?: number; error?: unknown }): string {
    const body = err.error as HubError | string | undefined;
    if (typeof body === 'string' && body) return body;
    if (body && typeof body === 'object' && body.detail) return body.detail;
    if (err.status === 403) return "Action refusée pour votre compte.";
    if (err.status === 404) return 'Fournisseur inconnu.';
    return `Erreur ${err.status || 'réseau'}.`;
  }
}
