/**
 * Textes et chiffres communs à « Mes clés », « Mes IA » et l'accueil (chantier modal-ia,
 * contrat v7 § 9.1). Un seul endroit pour les prix, les liens Modal et les messages d'erreur :
 * aucune page ne les écrit en dur.
 */

// ── Prix ────────────────────────────────────────────────────────────────────
/**
 * Prix Modal **relevé le 2026-12-12** sur https://modal.com/pricing (contrat modal-ia, rapport A) :
 * GPU L4 0,000206 $/s ≈ 0,74 $/h, hors CPU et mémoire du conteneur (≈ +10 à 15 %).
 * À relire sur cette page à chaque changement de catalogue ; c'est la seule copie du chiffre.
 */
export const PRICING = {
  source: 'https://modal.com/pricing',
  checkedOn: '2026-12-12',
  /** $ par heure d'usage effectif, par modèle déployé, selon le `gpu` du catalogue. */
  perHourUsd: { L4: 0.74 } as Record<string, number>,
  /** Arrêt d'un modèle après ce délai sans appel (`scaledown_window` des gabarits, en s). */
  idleStopS: 120,
  /**
   * Sorte `recon3d` (chantier atelier-3d-modal, relevé le 2026-12-13 sur la même page) : un calcul
   * occupe un GPU L4 (0,000222 $/s, la plus haute des deux valeurs lues), 4 cœurs et 16 Gio
   * (≈ 0,000062 $/s) ⇒ ≈ 1,02 $ par heure de calcul. Plafond d'un calcul : 2 h (gabarit).
   */
  recon3d: { perHourUsd: 1.02, maxHours: 2, buildMaxMin: 90 },
};

/** Ce dont la phrase de coût a besoin d'un service (`AiService`). */
export interface CostService {
  kind: string;
  gpu: string;
}

const decimalFr = (n: number) => n.toFixed(2).replace('.', ',');

/** Une phrase de coût pour une carte de « Mes IA », d'après la sorte et le GPU de chaque service. */
export function costSentence(services: CostService[]): string {
  const recon = services.filter(s => s.kind === 'recon3d');
  const models = services.filter(s => s.kind !== 'recon3d');
  const parts: string[] = [];
  if (models.length > 0 || recon.length === 0) {
    parts.push(modelsCost(models.map(s => s.gpu)));
  }
  if (recon.length > 0) {
    const r = PRICING.recon3d;
    parts.push(
      `Reconstruction 3D : ≈ ${decimalFr(r.perHourUsd)} $ par heure de calcul (GPU L4, processeur `
      + `et mémoire compris), facturée seulement pendant une reconstruction — ≈ `
      + `${decimalFr(r.perHourUsd / 6)} $ pour 10 min, ${r.maxHours} h au plus par calcul. `
      + `Rien n'est facturé au repos. La première construction compile COLMAP et OpenMVS : `
      + `jusqu'à ${r.buildMaxMin} min, facturées une fois par activation et par mise à jour.`,
    );
  }
  return parts.join(' ');
}

function modelsCost(gpus: string[]): string {
  const paid = gpus.filter(g => PRICING.perHourUsd[g] !== undefined);
  if (paid.length === 0) {
    return 'Coût : négligeable (modèles sur processeur, sans GPU).';
  }
  const byGpu = new Map<string, number>();
  for (const g of paid) byGpu.set(g, (byGpu.get(g) ?? 0) + 1);
  const parts = [...byGpu].map(([g, n]) => {
    const price = decimalFr(PRICING.perHourUsd[g]);
    return `≈ ${price} $ par heure d'usage effectif pour ${n === 1 ? 'le modèle' : `chacun des ${n} modèles`} sur GPU ${g}`;
  });
  const idleMin = Math.round(PRICING.idleStopS / 60);
  return `Coût : ${parts.join(' ; ')}. Rien n'est facturé au repos : un modèle s'arrête après `
    + `${idleMin} min sans appel. La construction initiale prend quelques minutes.`;
}

// ── Liens Modal ─────────────────────────────────────────────────────────────
export const MODAL_LINKS = {
  signup: 'https://modal.com/signup',
  pricing: 'https://modal.com/pricing',
  usage: 'https://modal.com/settings/usage',
  tokens: 'https://modal.com/settings/tokens',
};

/** Où obtenir la clé d'un fournisseur relayé, et ce qu'elle engage. */
export const KEY_HELP: Record<string, { url: string; site: string; text: string }> = {
  mistral: {
    url: 'https://console.mistral.ai/api-keys',
    site: 'console.mistral.ai',
    text: "Les appels sont facturés par Mistral, selon l'offre de votre compte. Fixez une limite de "
      + 'dépense dans sa console : le lab ne suit pas cette consommation.',
  },
  albert: {
    url: 'https://albert.sites.beta.gouv.fr/',
    site: 'albert.sites.beta.gouv.fr',
    text: "Service de la DINUM, réservé aux agents publics (accès par ProConnect), avec un nombre d'appels limité.",
  },
};

// ── Messages par code d'erreur ──────────────────────────────────────────────
/** `link` : page d'oauth-hub à proposer (`keys` ou `ai`). */
export interface ErrorMessage {
  text: string;
  action: string;
  link?: 'keys';
}

/**
 * Codes rendus par l'exécuteur (`modal/runner/ops.py`, `jobs.py`), par le suivi des jobs
 * (`runner_lost`, `api/views_ai.py`) et par les routes d'oauth-hub (`api/views_ai.py`, `DETAILS`).
 * Un code inconnu tombe sur `unknownError` : jamais une page vide.
 */
export const ERROR_MESSAGES: Record<string, ErrorMessage> = {
  // Exécuteur : échecs d'une construction, d'un arrêt, d'une vérification.
  credential_refused: {
    text: 'Modal refuse votre jeton : il est expiré, révoqué ou mal recopié.',
    action: 'Créez un nouveau jeton sur Modal et remplacez-le dans « Mes clés ».',
    link: 'keys',
  },
  deploy_failed: {
    text: "Modal n'a pas pu déployer l'un des modèles de cette application.",
    action: "Relancez ; si l'échec se répète, prévenez l'administrateur du lab.",
  },
  scope_failed: {
    text: "Modal a refusé de limiter la clé de cette application à son environnement.",
    action: "Rien n'a été remis à l'application. Relancez ; si l'échec se répète, prévenez l'administrateur du lab.",
  },
  proxy_token_failed: {
    text: "Modal n'a pas pu créer la clé d'accès de cette application.",
    action: "Relancez ; si l'échec se répète, prévenez l'administrateur du lab.",
  },
  billing_unavailable: {
    text: "Le lab n'a pas pu lire votre consommation chez Modal.",
    action: 'Sans effet sur vos IA. Consultez-la directement dans Modal, Settings → Usage & Billing.',
  },
  environment_failed: {
    text: "Modal n'a pas pu créer ou lire l'environnement de cette application dans votre compte.",
    action: "Relancez ; si l'échec se répète, regardez la liste des environnements de votre espace Modal, ou prévenez l'administrateur du lab.",
  },
  url_missing: {
    text: "Le modèle est déployé, mais Modal n'a pas rendu son adresse.",
    action: "Relancez ; si l'échec se répète, prévenez l'administrateur du lab.",
  },
  invalid_definition: {
    text: "La description d'IA de cette application n'est pas acceptée par le lab.",
    action: "Rien à faire de votre côté : prévenez le développeur de l'application ou l'administrateur du lab.",
  },
  modal_unavailable: {
    text: 'Modal ne répond pas pour le moment.',
    action: 'Réessayez dans quelques minutes.',
  },
  timeout: {
    text: 'Modal a mis trop de temps à répondre.',
    action: 'Relancez : une première construction (téléchargement des modèles, ou compilation de la '
      + 'reconstruction 3D, jusqu\'à 90 min) peut être longue.',
  },
  internal: {
    text: 'Erreur interne du service de déploiement du lab.',
    action: "Relancez ; si l'échec se répète, prévenez l'administrateur du lab.",
  },
  runner_lost: {
    text: "Le suivi de l'opération a été perdu (le service de déploiement du lab a redémarré).",
    action: 'Relancez.',
  },
  // Routes d'oauth-hub.
  runner_unavailable: {
    text: 'Le service de déploiement du lab est indisponible.',
    action: 'Réessayez plus tard.',
  },
  not_configured: {
    text: "Aucun jeton Modal n'est enregistré pour votre compte.",
    action: 'Déposez-le dans « Mes clés », puis revenez ici.',
    link: 'keys',
  },
  budget_reached: {
    text: "Crédit Modal du mois presque épuisé : l'IA reprend le mois prochain.",
    action: 'Votre consommation est affichée dans « Mes clés ».',
    link: 'keys',
  },
  busy: {
    text: 'Une opération est déjà en cours sur votre compte.',
    action: "Attendez qu'elle se termine (suivi dans sa carte), puis recommencez.",
  },
  queue_full: {
    text: "Trop d'opérations attendent leur tour dans le lab.",
    action: 'Réessayez dans quelques minutes.',
  },
  not_ready: {
    text: "L'IA de cette application n'est pas prête pour votre compte.",
    action: 'Activez-la ou attendez la fin de sa construction.',
  },
  not_found: {
    text: "Cette application n'a pas (ou plus) déclaré d'IA au lab.",
    action: 'Rechargez la page.',
  },
  forbidden: {
    text: "Action refusée pour votre compte.",
    action: "Si vous pensez que c'est une erreur, prévenez l'administrateur du lab.",
  },
  invalid: {
    text: 'Valeur refusée.',
    action: 'Vérifiez la saisie et recommencez.',
  },
};

export const unknownError: ErrorMessage = {
  text: "L'opération a échoué.",
  action: "Relancez ; si l'échec se répète, prévenez l'administrateur du lab avec le code ci-dessous.",
};

export function errorMessage(code: string | null | undefined): ErrorMessage {
  return (code && ERROR_MESSAGES[code]) || unknownError;
}

// ── Étapes d'un job (`step` de l'exécuteur) ─────────────────────────────────
export function stepLabel(step: string | null): string {
  if (!step) return '';
  const [name, svc] = step.split(':', 2);
  switch (name) {
    case 'check': return 'vérification du jeton';
    case 'billing': return 'lecture de la consommation';
    case 'environment': return "préparation de l'environnement";
    case 'deploy': return `déploiement du modèle « ${svc} »`;
    case 'url': return `lecture de l'adresse de « ${svc} »`;
    case 'proxy_token': return "création de la clé d'accès";
    case 'scope': return "limitation de la clé à l'environnement";
    case 'stop': return `arrêt de « ${svc} »`;
    case 'cleanup': return 'nettoyage';
    default: return step;
  }
}
