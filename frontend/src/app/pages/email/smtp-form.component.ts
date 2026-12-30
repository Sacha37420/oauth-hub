import { Component, computed, inject, input, linkedSignal, output, signal } from '@angular/core';
import { DatePipe } from '@angular/common';
import { FormsModule, NgForm } from '@angular/forms';

import { ApiService, HubError, SmtpAccount, SmtpDraft, SmtpTarget } from '../../core/api.service';

const EMPTY: SmtpDraft = {
  host: 'smtp.gmail.com', port: 587, security: 'starttls', username: '', password: '', from_email: '',
};

/** Un compte d'envoi : état, formulaire, essai, retrait. Sert au compte personnel et au repli. */
@Component({
  selector: 'app-smtp-form',
  standalone: true,
  imports: [DatePipe, FormsModule],
  templateUrl: './smtp-form.component.html',
  styleUrls: ['../ia-commun.scss', './email.component.scss'],
})
export class SmtpFormComponent {
  private api = inject(ApiService);

  /** `''` : mon compte ; `fallback/` : le compte de repli du lab. */
  target = input.required<SmtpTarget>();
  account = input.required<SmtpAccount | null>();
  changed = output<SmtpAccount | null>();

  /** Le mot de passe n'est jamais rendu par l'API : le champ repart toujours vide. */
  draft = linkedSignal<SmtpDraft>(() => {
    const a = this.account();
    return a
      ? { host: a.host, port: a.port, security: a.security, username: a.username, from_email: a.from_email, password: '' }
      : { ...EMPTY };
  });
  prefix = computed(() => (this.target() ? 'repli' : 'mien'));

  busy = signal<'' | 'save' | 'test' | 'remove'>('');
  notice = signal('');
  error = signal('');
  errorField = signal('');

  save(form: NgForm): void {
    const d = this.draft();
    this.start('save');
    this.api.putSmtp(this.target(), {
      ...d, host: d.host.trim(), username: d.username.trim(), from_email: d.from_email.trim(),
      // Google affiche ses mots de passe d'application par groupes de quatre, espaces compris.
      password: d.host.trim() === 'smtp.gmail.com' ? d.password.replace(/\s/g, '') : d.password,
    }).subscribe({
      next: (account) => {
        this.busy.set('');
        form.form.markAsPristine();     // l'essai porte sur le compte enregistré, pas sur la saisie
        this.notice.set('Compte enregistré. Envoyez un essai pour le vérifier.');
        this.changed.emit(account);
      },
      error: (err) => this.fail(err),
    });
  }

  test(): void {
    this.start('test');
    this.api.testSmtp(this.target()).subscribe({
      next: (r) => {
        this.busy.set('');
        this.notice.set(`Email d'essai envoyé à ${r.to}.`);
        const a = this.account();
        if (a) this.changed.emit({ ...a, last_ok_at: new Date().toISOString(), last_error: '', last_error_at: null });
      },
      error: (err) => this.fail(err),
    });
  }

  remove(): void {
    if (!confirm(this.target()
      ? 'Retirer le compte de repli ? Les personnes sans compte ne pourront plus envoyer.'
      : 'Retirer votre compte d’envoi ?')) return;
    this.start('remove');
    this.api.deleteSmtp(this.target()).subscribe({
      next: () => {
        this.busy.set('');
        this.notice.set('Compte retiré.');
        this.changed.emit(null);
      },
      error: (err) => this.fail(err),
    });
  }

  private start(what: 'save' | 'test' | 'remove'): void {
    this.busy.set(what);
    this.notice.set('');
    this.error.set('');
    this.errorField.set('');
  }

  private fail(err: { status?: number; error?: unknown }): void {
    const body = (err.error && typeof err.error === 'object' ? err.error : {}) as HubError;
    this.busy.set('');
    this.error.set(body.detail ?? `Échec (${err.status || 'réseau'}).`);
    this.errorField.set(body.field ?? '');
  }
}
