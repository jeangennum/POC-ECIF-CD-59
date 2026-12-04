/**
 * Client de l'API de géocodage (backend Azure Functions).
 *
 * Indépendant de SharePoint : la web part lui fournit un `Requeteur` basé sur
 * AadHttpClient (jeton Entra ID), le harnais de test local un simple fetch.
 */

export type Requeteur = (url: string, init: RequestInit) => Promise<Response>;

export interface IColonnesDetectees {
  adresse: string[];
  code_postal: string | null;
  code_insee: string | null;
  commune: string | null;
}

export interface IOngletAnalyse {
  onglet: string;
  ligne_entete: number;
  lignes: number;
  colonnes: string[];
  detection: IColonnesDetectees;
  notes: string[];
  apercu: Array<Record<string, string>>;
}

export interface IAnalyse {
  fichier: string;
  onglets: IOngletAnalyse[];
  ignores: Array<{ onglet: string; raison: string }>;
}

export interface IOptionsTraitement {
  ia: boolean;
  qpv: boolean;
  feuille?: string;
  colonnes?: Partial<IColonnesDetectees>;
}

export interface ILigneARelire {
  onglet?: string;
  ligne_excel?: number;
  statut: string;
  adresse_initiale: string;
  adresse_geocodee?: string | null;
  motif?: string;
  decision_ia?: string | null;
  proposition_ia?: string | null;
  viabilite_ia?: number | string | null;
  explication_ia?: string | null;
  proposition_ia_2?: string | null;
  viabilite_ia_2?: number | string | null;
  proposition_ia_3?: string | null;
  viabilite_ia_3?: number | string | null;
  longitude_wgs84?: number | null;
  latitude_wgs84?: number | null;
}

export interface IReintegration {
  date: string;
  fichier_reprise: string;
  lignes_reprise: number;
  avec_proposition: number;
  non_retrouvees: number;
  appliquees: number;
  suggestions: number;
  confirmations: number;
  refusees: number;
  sans_proposition: number;
  inexploitables: number;
  avant: Record<string, number>;
  apres: Record<string, number>;
}

export interface ISynthese {
  fichier: string;
  date: string;
  lignes: number;
  reprise_ia: boolean;
  qpv: boolean;
  par_statut: Array<{ statut: string; lignes: number; pourcentage: number }>;
  par_onglet: Array<Record<string, string | number>>;
  motifs: Array<{ statut: string; motif: string; lignes: number }>;
  qpv_situation?: Record<string, number>;
  ia?: {
    seuil_appliquee: number; seuil_suggestion: number; appliquees: number; suggestions: number;
    confirmations: number; sans_proposition: number; indisponible: number;
  };
  a_relire: ILigneARelire[];
  fichiers: { excel: string; csv_norme: string; geojson: string; csv: string[]; a_reprendre?: string };
  /** Excel des adresses aux statuts finaux non réussis, à faire compléter par l'agent IA. */
  a_reprendre?: { lignes: number; statuts: string[] };
  /** Bilan de la dernière réintégration des corrections de l'agent IA. */
  reintegration?: IReintegration;
}

export type Statut = 'en_attente' | 'en_cours' | 'termine' | 'erreur' | 'annule';

/** Étape du moteur, pour la liste détaillée de l'avancement. */
export interface IEtapeAvancement {
  code: string;
  libelle: string;
  etat: 'fait' | 'en_cours' | 'a_venir' | 'sans objet';
  elements?: number | null;
  unite: string;
}

export interface IAvancement {
  pourcentage: number;
  etape: string;
  onglet?: string;
  no_onglet?: number;
  nb_onglets?: number;
  /** Éléments traités / à traiter dans l'étape en cours, et leur unité (adresses, requêtes…). */
  fait?: number;
  total?: number;
  unite?: string;
  lignes?: number;
  /** Adresses distinctes déjà trouvées à l'adresse dans l'onglet en cours. */
  trouvees?: number | null;
  etapes?: IEtapeAvancement[];
  ecoule_s?: number;
  reste_s?: number | null;
}

export interface IEtat {
  id: string;
  fichier: string;
  statut: Statut;
  cree_le: string;
  termine_le?: string;
  options: Record<string, unknown>;
  avancement?: IAvancement;
  /** Le serveur ne donne plus de nouvelles (redémarrage…) : à arrêter puis relancer. */
  interrompu?: boolean;
  resume?: Record<string, number>;
  erreur?: string;
  synthese?: ISynthese;
  operation?: 'reintegration' | null;
  erreur_reintegration?: string | null;
}

export class ErreurApi extends Error {
  public constructor(message: string, public readonly statut: number) {
    super(message);
  }
}

export class ApiGeocodage {
  public constructor(private readonly base: string, private readonly requeteur: Requeteur) {
    this.base = base.replace(/\/+$/, '');
  }

  private async appel<T>(chemin: string, init: RequestInit = {}): Promise<T> {
    let rep: Response;
    try {
      rep = await this.requeteur(`${this.base}${chemin}`, init);
    } catch (e) {
      throw new ErreurApi(`Service de géocodage injoignable (${(e as Error).message}).`, 0);
    }
    if (rep.status === 204) {
      return undefined as unknown as T;
    }
    let corps: { erreur?: string } | undefined;
    try {
      corps = await rep.json();
    } catch {
      corps = undefined;
    }
    if (!rep.ok) {
      const message = corps?.erreur
        ?? (rep.status === 401 || rep.status === 403
          ? "Accès refusé au service de géocodage : l'autorisation d'API n'a peut-être pas été approuvée par l'administrateur."
          : `Erreur du service de géocodage (${rep.status}).`);
      throw new ErreurApi(message, rep.status);
    }
    return corps as T;
  }

  private static async envoi(fichier: File, options?: IOptionsTraitement): Promise<RequestInit> {
    const headers: Record<string, string> = {
      'Content-Type': 'application/octet-stream',
      'X-Nom-Fichier': encodeURIComponent(fichier.name)
    };
    if (options) {
      headers['X-Options'] = encodeURIComponent(JSON.stringify(options));
    }
    return { method: 'POST', headers, body: await fichier.arrayBuffer() };
  }

  public async analyser(fichier: File): Promise<IAnalyse> {
    return this.appel<IAnalyse>('/api/analyse', await ApiGeocodage.envoi(fichier));
  }

  public async lancer(fichier: File, options: IOptionsTraitement): Promise<string> {
    const r = await this.appel<{ id: string }>('/api/traitements', await ApiGeocodage.envoi(fichier, options));
    return r.id;
  }

  /** Dépose l'Excel « à reprendre » complété par l'agent IA ; le traitement repasse en file. */
  public async reintegrer(id: string, fichier: File): Promise<void> {
    await this.appel<{ id: string }>(`/api/traitements/${id}/reintegration`, await ApiGeocodage.envoi(fichier));
  }

  public etat(id: string): Promise<IEtat> {
    return this.appel<IEtat>(`/api/traitements/${id}`, { method: 'GET' });
  }

  public async historique(): Promise<IEtat[]> {
    const r = await this.appel<{ traitements: IEtat[] }>('/api/traitements', { method: 'GET' });
    return r.traitements;
  }

  /** Arrête un traitement en attente ou en cours (le moteur est arrêté sous 3 s). */
  public annuler(id: string): Promise<IEtat> {
    return this.appel<IEtat>(`/api/traitements/${id}/annulation`, { method: 'POST' });
  }

  public supprimer(id: string): Promise<void> {
    return this.appel<void>(`/api/traitements/${id}`, { method: 'DELETE' });
  }

  public async telecharger(id: string, nom: string): Promise<Blob> {
    const rep = await this.requeteur(`${this.base}/api/traitements/${id}/fichiers/${encodeURIComponent(nom)}`,
      { method: 'GET' });
    if (!rep.ok) {
      throw new ErreurApi(`Téléchargement impossible (${rep.status}).`, rep.status);
    }
    return rep.blob();
  }
}
