import { Component, inject, OnInit, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Observable } from 'rxjs';

import { ApiService, HubError, MailApp, SmtpAccount, SmtpOverview } from '../../core/api.service';
import { SmtpFormComponent } from './smtp-form.component';

/** Page « Mon email » : mon compte d'envoi ; pour `admins`, le repli et les apps qui envoient. */
@Component({
  selector: 'app-email',
  standalone: true,
  imports: [FormsModule, SmtpFormComponent],
  templateUrl: './email.component.html',
  styleUrls: ['../ia-commun.scss', './email.component.scss'],
})
export class EmailComponent implements OnInit {
  private api = inject(ApiService);

  overview = signal<SmtpOverview | null>(null);
  apps = signal<MailApp[]>([]);
  error = signal('');
  appError = signal('');
  busy = signal(false);
  draft = { app: '', owner_uid: '' };

  ngOnInit(): void {
    this.api.getSmtp().subscribe({
      next: (o) => {
        this.overview.set(o);
        if (o.is_lab_admin) this.loadApps();
      },
      error: (err) => this.error.set(this.message(err, 'Impossible de charger vos réglages d’envoi')),
    });
  }

  setMine(mine: SmtpAccount | null): void {
    this.overview.update(o => o && { ...o, mine });
  }

  setFallback(fallback: SmtpAccount | null): void {
    this.overview.update(o => o && { ...o, fallback, has_fallback: !!fallback });
  }

  addApp(): void {
    const app = this.draft.app.trim();
    if (this.apps().some(a => a.app === app)) {
      this.appError.set(`« ${app} » est déjà dans la liste.`);
      return;
    }
    this.write(this.api.putMailApp(app, { owner_uid: this.draft.owner_uid.trim() }),
      () => { this.draft = { app: '', owner_uid: '' }; });
  }

  toggle(a: MailApp): void {
    this.write(this.api.putMailApp(a.app, {
      owner_uid: a.owner_uid, service_client: a.service_client, frontend_client: a.frontend_client, enabled: !a.enabled,
    }));
  }

  removeApp(a: MailApp): void {
    if (confirm(`Retirer « ${a.app} » ? Elle ne pourra plus envoyer d'email.`)) this.write(this.api.deleteMailApp(a.app));
  }

  private write(request: Observable<unknown>, done: () => void = () => {}): void {
    this.busy.set(true);
    this.appError.set('');
    request.subscribe({
      next: () => { this.busy.set(false); done(); this.loadApps(); },
      error: (err: { status?: number; error?: unknown }) => {
        this.busy.set(false);
        this.appError.set(this.message(err, 'Modification refusée'));
      },
    });
  }

  private loadApps(): void {
    this.api.listMailApps().subscribe({
      next: (list) => this.apps.set(list),
      error: (err) => this.appError.set(this.message(err, 'Impossible de charger la liste')),
    });
  }

  private message(err: { status?: number; error?: unknown }, fallback: string): string {
    const body = (err.error && typeof err.error === 'object' ? err.error : {}) as HubError;
    return body.detail ?? `${fallback} (${err.status || 'réseau'}).`;
  }
}
