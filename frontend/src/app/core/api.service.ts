import { Injectable, inject } from '@angular/core';
import { HttpClient } from '@angular/common/http';
import { Observable } from 'rxjs';
import { apiUrl } from './env';

/** Un site OAuth enregistré dans le coffre. Ne porte JAMAIS le client_secret :
 *  l'API ne le renvoie pas, seulement `has_client_secret`. */
export interface Provider {
  slug: string;
  /** `static_keys` : fournisseur à jeton fixe (Modal), géré dans « Mes clés ». */
  kind: 'oauth2' | 'static_keys';
  display_name: string;
  authorization_url: string;
  token_url: string;
  client_id: string;
  has_client_secret: boolean;
  is_configured: boolean;
  default_scopes: string;
  scope_separator: string;
  use_pkce: boolean;
  account_url: string;
  account_label_field: string;
  enabled: boolean;
  notes: string;
  updated_at: string;
  updated_by: string;
  /** URI de rappel à enregistrer côté site — calculée par le backend. */
  callback_uri: string;
}

/** Champs modifiables ; `client_secret` est en écriture seule (vide = inchangé). */
export type ProviderDraft = Partial<Provider> & { client_secret?: string };

export interface Connection {
  provider: string;
  provider_display_name: string;
  scope: string;
  account_label: string;
  expires_at: string | null;
  is_expired: boolean;
  has_refresh_token: boolean;
  created_at: string;
  updated_at: string;
}

/** Une app du lab autorisée à réclamer les jetons amont de ses utilisateurs.
 *  `locked` = autorisation en dur côté backend (oauth-hub elle-même) : la ligne
 *  est renvoyée pour que la page dise la vérité sur qui peut obtenir un jeton,
 *  mais elle n'est ni modifiable ni supprimable. */
export interface TrustedClient {
  client_id: string;
  description: string;
  enabled: boolean;
  locked: boolean;
  created_at: string | null;
  updated_at: string | null;
  updated_by: string;
}

export type TrustedClientDraft = Pick<
  TrustedClient, 'client_id' | 'description' | 'enabled'
>;

// ── Clés fixes (Modal) et IA par app — contrat modal-ia I1.3 ────────────────

/** Une ligne de `GET /api/keys/`. Le secret n'est jamais rendu. */
export interface KeyProvider {
  provider: string;
  display_name: string;
  credential_fields: string[];
  credential: {
    configured: boolean;
    label: string;
    updated_at: string | null;
  };
  cost_month_usd: number | null;
  cost_at: string | null;
  /** `null` : le lab ne suit pas la dépense de ce fournisseur (Mistral, Albert). */
  cap_usd: number | null;
  credit_usd: number | null;
  /** Le fournisseur a refusé la clé pendant un appel : à remplacer. */
  refused?: boolean;
}

/** Corps de `PUT /api/keys/<slug>/credential/` : un champ par
 *  `credential_fields`, plus `label` facultatif. */
export type CredentialDraft = Record<string, string>;

export interface CredentialSaved {
  provider: string;
  configured: true;
  label: string;
  updated_at: string;
}

export interface AiService {
  name: string;
  kind: string;
  model: string;
  gpu: string;
}

export type ActivationState = 'building' | 'ready' | 'error' | 'outdated' | 'stopping';

export interface AiActivation {
  state: ActivationState;
  endpoints: Record<string, string>;
  /** Identifiant du jeton de proxy — pas le secret. */
  key_id: string;
  updated_at: string;
  error_code: string | null;
  outdated: boolean;
}

/** Fournisseur déjà en service (Mistral, Albert), relayé par oauth-hub : rien à construire. */
export interface AiOption {
  provider: string;
  display_name: string;
  models: { id: string; label: string }[];
  configured: boolean;
  refused: boolean;
}

/** Fournisseur choisi pour une app ; `model` : `null` pour celui de sa définition. */
export interface AiChoice {
  provider: string;
  model: string | null;
  options: AiOption[];
}

/** Une ligne de `GET /api/ai/`. */
export interface AiApp {
  app: string;
  /** Nom lisible déclaré par l'app (`lab-ai.json`, contrat I1.4 v7) ; repli : `app`. */
  title: string;
  provider: string;
  services: AiService[];
  activation: AiActivation | null;
  /** `null` : l'app n'admet que le fournisseur de sa définition. */
  choice: AiChoice | null;
}

/** `POST /api/ai/<app>/activate` : 202 (job lancé) ou 200 (déjà prêt). */
export interface ActivateResponse {
  app: string;
  state: 'building' | 'ready';
  job_id?: string;
}

/** `DELETE /api/ai/<app>/activate` : 202 avec corps, ou 204 sans. */
export interface DeactivateResponse {
  app: string;
  state: 'stopping';
  job_id: string;
}

export interface RotateResponse {
  app: string;
  key_id: string;
}

export type JobState = 'queued' | 'running' | 'succeeded' | 'failed';

export interface AiJob {
  job_id: string;
  state: JobState;
  step: string | null;
  error_code: string | null;
}

// ── Envoi d'emails ──────────────────────────────────────────────────────────

export type SmtpSecurity = 'starttls' | 'ssl' | 'none';
/** Segment d'URL : mon compte, ou le compte de repli du lab. */
export type SmtpTarget = '' | 'fallback/';

/** Un compte d'envoi. Le mot de passe n'est jamais rendu. */
export interface SmtpAccount {
  host: string;
  port: number;
  security: SmtpSecurity;
  username: string;
  from_email: string;
  has_password: boolean;
  updated_at: string;
  last_ok_at: string | null;
  last_error: string;
  last_error_at: string | null;
}

/** `password` vide : garder l'ancien (refusé si le serveur ou l'identifiant change). */
export type SmtpDraft = Pick<SmtpAccount, 'host' | 'port' | 'security' | 'username' | 'from_email'> & { password: string };

export interface SmtpOverview {
  mine: SmtpAccount | null;
  has_fallback: boolean;
  is_lab_admin: boolean;
  /** Présent pour un administrateur du lab seulement. */
  fallback?: SmtpAccount | null;
}

export interface MailApp {
  app: string;
  service_client: string;
  frontend_client: string;
  owner_uid: string;
  enabled: boolean;
  updated_at: string;
  updated_by: string;
}

/** Corps d'erreur d'oauth-hub : `{detail, code}` + champs propres au code. */
export interface HubError {
  detail?: string;
  code?: string;
  field?: string;
  manage_url?: string;
  cost_month_usd?: number | null;
  cap_usd?: number;
  state?: string | null;
}

export interface Me {
  email: string;
  username: string;
  groups: string[];
  is_vault_admin: boolean;
  client_id: string;
}

@Injectable({ providedIn: 'root' })
export class ApiService {
  private http = inject(HttpClient);

  private get base(): string {
    return apiUrl();
  }

  getMe(): Observable<Me> {
    return this.http.get<Me>(`${this.base}/api/me/`);
  }

  // ── Coffre (lecture : tout le lab ; écriture : devs) ───────────────────────
  listProviders(): Observable<Provider[]> {
    return this.http.get<Provider[]>(`${this.base}/api/providers/`);
  }

  createProvider(draft: ProviderDraft): Observable<Provider> {
    return this.http.post<Provider>(`${this.base}/api/providers/`, draft);
  }

  updateProvider(slug: string, draft: ProviderDraft): Observable<Provider> {
    return this.http.patch<Provider>(`${this.base}/api/providers/${slug}/`, draft);
  }

  deleteProvider(slug: string): Observable<void> {
    return this.http.delete<void>(`${this.base}/api/providers/${slug}/`);
  }

  // ── Apps autorisées (lecture : tout le lab ; écriture : devs) ─────────────
  listTrustedClients(): Observable<TrustedClient[]> {
    return this.http.get<TrustedClient[]>(`${this.base}/api/trusted-clients/`);
  }

  createTrustedClient(draft: TrustedClientDraft): Observable<TrustedClient> {
    return this.http.post<TrustedClient>(`${this.base}/api/trusted-clients/`, draft);
  }

  updateTrustedClient(
    clientId: string, draft: Partial<TrustedClientDraft>,
  ): Observable<TrustedClient> {
    return this.http.patch<TrustedClient>(
      `${this.base}/api/trusted-clients/${encodeURIComponent(clientId)}/`, draft,
    );
  }

  deleteTrustedClient(clientId: string): Observable<void> {
    return this.http.delete<void>(
      `${this.base}/api/trusted-clients/${encodeURIComponent(clientId)}/`,
    );
  }

  // ── Mes clés (fournisseurs à clés fixes) ──────────────────────────────────
  listKeys(): Observable<KeyProvider[]> {
    return this.http.get<KeyProvider[]>(`${this.base}/api/keys/`);
  }

  putCredential(slug: string, body: CredentialDraft): Observable<CredentialSaved> {
    return this.http.put<CredentialSaved>(
      `${this.base}/api/keys/${encodeURIComponent(slug)}/credential/`, body,
    );
  }

  deleteCredential(slug: string): Observable<void> {
    return this.http.delete<void>(
      `${this.base}/api/keys/${encodeURIComponent(slug)}/credential/`,
    );
  }

  // ── Mes IA (environnements par app) ───────────────────────────────────────
  listAi(): Observable<AiApp[]> {
    return this.http.get<AiApp[]>(`${this.base}/api/ai/`);
  }

  chooseAi(app: string, provider: string, model?: string): Observable<AiChoice> {
    return this.http.put<AiChoice>(
      `${this.base}/api/ai/${encodeURIComponent(app)}/choice`, { provider, ...(model ? { model } : {}) },
    );
  }

  activateAi(app: string): Observable<ActivateResponse> {
    return this.http.post<ActivateResponse>(
      `${this.base}/api/ai/${encodeURIComponent(app)}/activate`, null,
    );
  }

  /** 202 `{app, state: "stopping", job_id}` ou 204 (rien à arrêter → null). */
  deactivateAi(app: string): Observable<DeactivateResponse | null> {
    return this.http.delete<DeactivateResponse | null>(
      `${this.base}/api/ai/${encodeURIComponent(app)}/activate`,
    );
  }

  rotateAi(app: string): Observable<RotateResponse> {
    return this.http.post<RotateResponse>(
      `${this.base}/api/ai/${encodeURIComponent(app)}/rotate`, null,
    );
  }

  getAiJob(app: string): Observable<AiJob> {
    return this.http.get<AiJob>(`${this.base}/api/ai/${encodeURIComponent(app)}/job`);
  }

  // ── Mon email ─────────────────────────────────────────────────────────────
  getSmtp(): Observable<SmtpOverview> {
    return this.http.get<SmtpOverview>(`${this.base}/api/smtp/`);
  }

  putSmtp(target: SmtpTarget, draft: SmtpDraft): Observable<SmtpAccount> {
    return this.http.put<SmtpAccount>(`${this.base}/api/smtp/${target}`, draft);
  }

  deleteSmtp(target: SmtpTarget): Observable<void> {
    return this.http.delete<void>(`${this.base}/api/smtp/${target}`);
  }

  testSmtp(target: SmtpTarget): Observable<{ sent: true; to: string }> {
    return this.http.post<{ sent: true; to: string }>(`${this.base}/api/smtp/${target}test`, null);
  }

  listMailApps(): Observable<MailApp[]> {
    return this.http.get<MailApp[]>(`${this.base}/api/smtp/apps/`);
  }

  putMailApp(app: string, body: Pick<MailApp, 'owner_uid'> & Partial<MailApp>): Observable<MailApp> {
    return this.http.put<MailApp>(`${this.base}/api/smtp/apps/${encodeURIComponent(app)}/`, body);
  }

  deleteMailApp(app: string): Observable<void> {
    return this.http.delete<void>(`${this.base}/api/smtp/apps/${encodeURIComponent(app)}/`);
  }

  // ── Mes connexions ────────────────────────────────────────────────────────
  listConnections(): Observable<Connection[]> {
    return this.http.get<Connection[]>(`${this.base}/api/connections/`);
  }

  disconnect(slug: string): Observable<void> {
    return this.http.delete<void>(`${this.base}/api/connections/${slug}/`);
  }

  /** Demande l'URL d'autorisation. Le backend ne redirige pas lui-même :
   *  une 302 sur un `fetch()` serait suivie en arrière-plan et l'écran de
   *  consentement du site ne s'afficherait jamais. */
  authorize(slug: string, returnUrl?: string): Observable<{ authorization_url: string }> {
    const query = returnUrl ? `?return_url=${encodeURIComponent(returnUrl)}` : '';
    return this.http.get<{ authorization_url: string }>(
      `${this.base}/api/providers/${slug}/authorize/${query}`,
    );
  }
}
