import * as React from 'react';
import {
  Checkbox, DefaultButton, Dropdown, type IDropdownOption, Link, MessageBar, MessageBarType,
  PrimaryButton, Spinner, SpinnerSize, Stack, Text
} from '@fluentui/react';
import {
  type ApiGeocodage, type IAnalyse, type IColonnesDetectees, type IEtat, type IOngletAnalyse
} from '../services/ApiGeocodage';
import { Avancement } from './Avancement';
import { Resultats } from './Resultats';
import { styles } from './styles';

export interface IGeocodageBanProps {
  /** Client de l'API ; undefined tant que l'URL n'est pas configurée dans le volet de propriétés. */
  api: ApiGeocodage | undefined;
  iaDisponible: boolean;
  qpvDisponible: boolean;
  /** Dépose un fichier de résultat dans la bibliothèque SharePoint configurée ; renvoie son URL. */
  enregistrer?: (nom: string, contenu: Blob) => Promise<string>;
}

type Etape = 'depot' | 'analyse' | 'verification' | 'traitement' | 'resultat';
const EXTENSIONS = ['.xlsx', '.xlsm', '.xls', '.csv'];
const TOUS = '__tous__';
const AUCUNE = '__aucune__';

function message(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

const EN_COURS = ['en_attente', 'en_cours'];

/** Libellé court de l'état d'un traitement dans « Mes traitements récents ». */
function libelleHistorique(h: IEtat): string {
  if (h.statut === 'termine' && h.resume) {
    const total = Object.keys(h.resume).reduce((n: number, k: string) => n + (h.resume?.[k] ?? 0), 0);
    return `${h.resume["Réussi à l'adresse"] ?? 0} / ${total} à l'adresse`;
  }
  if (h.interrompu) {
    return 'interrompu (serveur redémarré)';
  }
  if (h.statut === 'en_cours') {
    const p = Math.floor(h.avancement?.pourcentage ?? 0);
    return `${h.operation === 'reintegration' ? 'réintégration' : 'en cours'} · ${p} %`;
  }
  return { en_attente: 'en file d’attente', erreur: 'échec', annule: 'arrêté', termine: 'terminé' }[h.statut] ?? h.statut;
}

export default function GeocodageBan(props: IGeocodageBanProps): React.ReactElement {
  const { api } = props;
  const [etape, setEtape] = React.useState<Etape>('depot');
  const [erreur, setErreur] = React.useState<string>('');
  const [fichier, setFichier] = React.useState<File | undefined>();
  const [analyse, setAnalyse] = React.useState<IAnalyse | undefined>();
  const [onglet, setOnglet] = React.useState<string>(TOUS);
  const [colonnes, setColonnes] = React.useState<IColonnesDetectees | undefined>();
  const [ia, setIa] = React.useState<boolean>(props.iaDisponible);
  const [qpv, setQpv] = React.useState<boolean>(props.qpvDisponible);
  const [etat, setEtat] = React.useState<IEtat | undefined>();
  const [historique, setHistorique] = React.useState<IEtat[]>([]);
  const [survol, setSurvol] = React.useState<boolean>(false);
  const [info, setInfo] = React.useState<string>('');
  const entree = React.useRef<HTMLInputElement>(null);

  const chargerHistorique = React.useCallback(async (): Promise<void> => {
    if (!api) {
      return;
    }
    try {
      setHistorique(await api.historique());
    } catch {
      setHistorique([]);
    }
  }, [api]);

  React.useEffect(() => {
    if (etape === 'depot') {
      chargerHistorique().catch(() => undefined);
    }
  }, [etape, chargerHistorique]);

  // Historique rafraîchi toutes les 5 s tant qu'un traitement y est en cours.
  const actifs = historique.some(h => EN_COURS.indexOf(h.statut) >= 0 && !h.interrompu);
  React.useEffect(() => {
    if (etape !== 'depot' || !actifs) {
      return undefined;
    }
    const m = window.setInterval(() => { chargerHistorique().catch(() => undefined); }, 5000);
    return () => window.clearInterval(m);
  }, [etape, actifs, chargerHistorique]);

  const arreter = async (id: string): Promise<void> => {
    if (!api) {
      return;
    }
    try {
      const e = await api.annuler(id);
      setInfo(e.statut === 'termine'
        ? 'Réintégration arrêtée : l’Excel de base et les statistiques sont inchangés.'
        : `Traitement de ${e.fichier} arrêté.`);
      await chargerHistorique();
    } catch (err) {
      setErreur(message(err));
    }
  };

  const retirer = async (id: string): Promise<void> => {
    if (!api) {
      return;
    }
    try {
      await api.supprimer(id);
      await chargerHistorique();
    } catch (err) {
      setErreur(message(err));
    }
  };

  // Suivi du traitement en cours (toutes les 2 s).
  React.useEffect(() => {
    if (etape !== 'traitement' || !etat || !api) {
      return undefined;
    }
    let actif = true;
    const id = etat.id;
    const minuterie = window.setInterval(() => {
      api.etat(id).then(e => {
        if (!actif) {
          return;
        }
        setEtat(e);
        if (e.statut === 'termine') {
          setEtape('resultat');
        } else if (e.statut === 'annule') {
          setInfo(`Traitement de ${e.fichier} arrêté.`);
          setEtape('depot');
        } else if (e.statut === 'erreur') {
          setErreur(`Le traitement a échoué : ${e.erreur ?? 'erreur inconnue'}`);
          setEtape('depot');
        }
      }).catch(err => {
        if (actif) {
          setErreur(message(err));
        }
      });
    }, 2000);
    return () => {
      actif = false;
      window.clearInterval(minuterie);
    };
  }, [etape, etat?.id, api]);

  const choisirOnglet = (a: IAnalyse, nom: string): void => {
    setOnglet(nom);
    const o = a.onglets.find(x => x.onglet === nom) ?? a.onglets[0];
    setColonnes(o ? { ...o.detection } : undefined);
  };

  const deposer = async (f: File | undefined): Promise<void> => {
    if (!f || !api) {
      return;
    }
    setErreur('');
    const ext = f.name.slice(f.name.lastIndexOf('.')).toLowerCase();
    if (EXTENSIONS.indexOf(ext) < 0) {
      setErreur('Format non pris en charge : déposez un fichier Excel (.xlsx, .xls) ou CSV.');
      return;
    }
    setFichier(f);
    setEtape('analyse');
    try {
      const a = await api.analyser(f);
      if (a.onglets.length === 0) {
        throw new Error('Aucune colonne d’adresse reconnue dans ce fichier. ' +
          a.ignores.map(i => `${i.onglet} : ${i.raison}`).join(' ; '));
      }
      setAnalyse(a);
      choisirOnglet(a, a.onglets.length > 1 ? TOUS : a.onglets[0].onglet);
      setEtape('verification');
    } catch (e) {
      setErreur(message(e));
      setEtape('depot');
    }
  };

  const lancer = async (): Promise<void> => {
    if (!api || !fichier || !analyse) {
      return;
    }
    setErreur('');
    const unOnglet = onglet !== TOUS ? analyse.onglets.find(o => o.onglet === onglet) : undefined;
    // Colonnes envoyées seulement si l'utilisateur les a modifiées (sinon détection du serveur).
    const modifiees = unOnglet && colonnes && JSON.stringify(colonnes) !== JSON.stringify(unOnglet.detection);
    try {
      const id = await api.lancer(fichier, {
        ia, qpv, feuille: unOnglet && analyse.onglets.length > 1 ? unOnglet.onglet : undefined,
        colonnes: modifiees ? colonnes : undefined
      });
      setEtat({ id, fichier: fichier.name, statut: 'en_attente', cree_le: new Date().toISOString(), options: {},
        avancement: { pourcentage: 0, etape: 'en file d’attente' } });
      setEtape('traitement');
    } catch (e) {
      setErreur(message(e));
    }
  };

  const ouvrir = async (id: string): Promise<void> => {
    if (!api) {
      return;
    }
    try {
      const e = await api.etat(id);
      setEtat(e);
      setEtape(e.statut === 'termine' ? 'resultat' : EN_COURS.indexOf(e.statut) >= 0 ? 'traitement' : 'depot');
      if (e.statut === 'erreur') {
        setErreur(`Ce traitement a échoué : ${e.erreur ?? ''}`);
      } else if (e.statut === 'annule') {
        setInfo('Ce traitement a été arrêté : redéposez le fichier pour le relancer.');
      }
    } catch (err) {
      setErreur(message(err));
    }
  };

  const recommencer = (): void => {
    setEtape('depot');
    setFichier(undefined);
    setAnalyse(undefined);
    setEtat(undefined);
    setErreur('');
    setInfo('');
  };

  if (!api) {
    return (
      <section className={styles.racine}>
        <MessageBar messageBarType={MessageBarType.warning}>
          Web part non configurée : renseignez l&apos;adresse du service de géocodage dans le volet de propriétés.
        </MessageBar>
      </section>
    );
  }

  const ongletCourant: IOngletAnalyse | undefined = analyse?.onglets.find(o => o.onglet === onglet);

  return (
    <section className={styles.racine}>
      <Text block as="h2" variant="xLarge" className={styles.titre}>Géocodage d&apos;un fichier d&apos;adresses (BAN)</Text>
      {erreur && (
        <MessageBar messageBarType={MessageBarType.error} onDismiss={() => setErreur('')} isMultiline>
          {erreur}
        </MessageBar>
      )}
      {info && (
        <MessageBar messageBarType={MessageBarType.info} onDismiss={() => setInfo('')}>{info}</MessageBar>
      )}

      {etape === 'depot' && (
        <Stack tokens={{ childrenGap: 16 }}>
          <div
            className={`${styles.zoneDepot} ${survol ? styles.zoneDepotActive : ''}`}
            role="button" tabIndex={0} aria-label="Déposer un fichier Excel ou CSV, ou cliquer pour le choisir"
            onClick={() => entree.current?.click()}
            onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') { entree.current?.click(); } }}
            onDragOver={e => { e.preventDefault(); setSurvol(true); }}
            onDragLeave={() => setSurvol(false)}
            onDrop={e => { e.preventDefault(); setSurvol(false); deposer(e.dataTransfer.files[0]).catch(() => undefined); }}
          >
            <Text variant="large" block>Glissez-déposez votre fichier ici</Text>
            <Text block className={styles.discret}>ou cliquez pour le choisir · Excel (.xlsx, .xls) ou CSV · 50 Mo maximum</Text>
            <input ref={entree} type="file" hidden accept={EXTENSIONS.join(',')}
              onChange={e => { deposer(e.target.files?.[0]).catch(() => undefined); e.target.value = ''; }} />
          </div>
          {historique.length > 0 && (
            <div>
              <Text variant="mediumPlus" block className={styles.sousTitre}>Mes traitements récents</Text>
              <ul className={styles.historique}>
                {historique.slice(0, 8).map(h => (
                  <li key={h.id}>
                    <Link onClick={() => { ouvrir(h.id).catch(() => undefined); }}>{h.fichier}</Link>
                    <span className={styles.discret}>
                      {' · '}{new Date(h.cree_le).toLocaleString('fr-FR', { day: '2-digit', month: '2-digit', year: 'numeric', hour: '2-digit', minute: '2-digit' })}
                      {' · '}{libelleHistorique(h)}
                    </span>
                    {EN_COURS.indexOf(h.statut) >= 0 && (
                      <Link className={styles.lienAction} aria-label={`Arrêter le traitement de ${h.fichier}`}
                        onClick={() => { arreter(h.id).catch(() => undefined); }}>Arrêter</Link>
                    )}
                    {(h.statut === 'annule' || h.statut === 'erreur') && (
                      <Link className={styles.lienAction} aria-label={`Retirer ${h.fichier} de la liste`}
                        onClick={() => { retirer(h.id).catch(() => undefined); }}>Retirer</Link>
                    )}
                  </li>
                ))}
              </ul>
              <Text className={styles.discret} block>
                Les résultats sont conservés 30 jours sur le serveur, le fichier déposé est effacé dès la fin du traitement.
              </Text>
            </div>
          )}
        </Stack>
      )}

      {etape === 'analyse' && <Spinner size={SpinnerSize.large} label={`Lecture de ${fichier?.name ?? 'votre fichier'}…`} />}

      {etape === 'verification' && analyse && (
        <Stack tokens={{ childrenGap: 16 }}>
          <Text block>
            <strong>{analyse.fichier}</strong> : {analyse.onglets.reduce((n, o) => n + o.lignes, 0)} lignes
            {analyse.onglets.length > 1 ? ` dans ${analyse.onglets.length} onglets` : ''}.
            Vérifiez les colonnes reconnues avant de lancer le géocodage.
          </Text>
          {analyse.ignores.length > 0 && (
            <MessageBar messageBarType={MessageBarType.info}>
              Onglet(s) ignoré(s) : {analyse.ignores.map(i => `${i.onglet} (${i.raison})`).join(', ')}
            </MessageBar>
          )}
          {analyse.onglets.length > 1 && (
            <Dropdown label="Onglet à traiter" selectedKey={onglet}
              options={[{ key: TOUS, text: 'Tous les onglets (colonnes détectées automatiquement)' },
                ...analyse.onglets.map(o => ({ key: o.onglet, text: `${o.onglet} (${o.lignes} lignes)` }))]}
              onChange={(_, o) => o && choisirOnglet(analyse, String(o.key))} />
          )}
          {ongletCourant && colonnes && (
            <ChoixColonnes onglet={ongletCourant} colonnes={colonnes} onChange={setColonnes} />
          )}
          <Stack tokens={{ childrenGap: 8 }}>
            <Checkbox label="Reprise par IA des adresses non trouvées" checked={ia} disabled={!props.iaDisponible}
              onChange={(_, v) => setIa(!!v)} />
            {ia && (
              <Text className={styles.discret} block>
                Seules les lignes d&apos;adresse (voie, code postal, commune) des adresses introuvables sont envoyées au
                modèle d&apos;IA du Département, jamais les autres colonnes (noms, identifiants…). Les corrections sont
                vérifiées par la BAN et restent à valider (statut « Corrigé par IA »).
              </Text>
            )}
            <Checkbox label="Croiser avec les quartiers prioritaires (dans le QPV / à moins de 500 m)" checked={qpv}
              disabled={!props.qpvDisponible} onChange={(_, v) => setQpv(!!v)} />
          </Stack>
          <Stack horizontal tokens={{ childrenGap: 8 }}>
            <PrimaryButton text="Lancer le géocodage" onClick={() => { lancer().catch(() => undefined); }}
              disabled={!!colonnes && colonnes.adresse.length === 0} />
            <DefaultButton text="Changer de fichier" onClick={recommencer} />
          </Stack>
        </Stack>
      )}

      {etape === 'traitement' && etat && (
        <Avancement etat={etat} onRetour={recommencer} onArreter={async () => {
          try {
            const e = await api.annuler(etat.id);
            if (e.statut === 'termine') {
              setEtat(await api.etat(etat.id));
              setEtape('resultat');
            } else {
              recommencer();
              setInfo(`Traitement de ${e.fichier} arrêté.`);
            }
          } catch (err) {
            setErreur(message(err));
          }
        }} />
      )}

      {etape === 'resultat' && etat?.synthese && (
        <Resultats api={api} etat={etat} synthese={etat.synthese} enregistrer={props.enregistrer}
          onNouveau={recommencer}
          onReintegration={() => {
            setEtat({ ...etat, statut: 'en_attente', operation: 'reintegration', synthese: undefined,
              avancement: { pourcentage: 0, etape: 'réintégration des corrections de l’agent IA' } });
            setEtape('traitement');
          }}
          onSupprime={() => { recommencer(); }} />
      )}
    </section>
  );
}

interface IChoixColonnesProps {
  onglet: IOngletAnalyse;
  colonnes: IColonnesDetectees;
  onChange: (c: IColonnesDetectees) => void;
}

function ChoixColonnes({ onglet, colonnes, onChange }: IChoixColonnesProps): React.ReactElement {
  const options: IDropdownOption[] = onglet.colonnes.map(c => ({ key: c, text: c }));
  const avecAucune: IDropdownOption[] = [{ key: AUCUNE, text: '(aucune)' }, ...options];
  const simple = (cle: 'code_postal' | 'code_insee' | 'commune', label: string): React.ReactElement => (
    <Dropdown label={label} selectedKey={colonnes[cle] ?? AUCUNE} options={avecAucune} className={styles.choix}
      onChange={(_, o) => o && onChange({ ...colonnes, [cle]: o.key === AUCUNE ? null : String(o.key) })} />
  );
  const visibles = Array.from(new Set([...colonnes.adresse, colonnes.code_postal, colonnes.code_insee, colonnes.commune]
    .filter((c): c is string => !!c)));
  return (
    <Stack tokens={{ childrenGap: 12 }}>
      <Stack horizontal wrap tokens={{ childrenGap: 12 }}>
        <Dropdown label="Colonnes d'adresse (dans l'ordre)" multiSelect selectedKeys={colonnes.adresse}
          options={options} className={styles.choixLarge}
          onChange={(_, o) => {
            if (!o) {
              return;
            }
            const k = String(o.key);
            onChange({ ...colonnes, adresse: o.selected ? [...colonnes.adresse, k] : colonnes.adresse.filter(x => x !== k) });
          }} />
        {simple('code_postal', 'Code postal')}
        {simple('code_insee', 'Code INSEE')}
        {simple('commune', 'Commune')}
      </Stack>
      {colonnes.adresse.length === 0 && (
        <MessageBar messageBarType={MessageBarType.warning}>Choisissez au moins une colonne d&apos;adresse.</MessageBar>
      )}
      <div className={styles.defilement}>
        <table className={styles.tableau}>
          <caption className={styles.legendeTableau}>Aperçu des 5 premières lignes (onglet {onglet.onglet})</caption>
          <thead><tr>{visibles.map(c => <th key={c} scope="col">{c}</th>)}</tr></thead>
          <tbody>
            {onglet.apercu.map((l, i) => (
              <tr key={i}>{visibles.map(c => <td key={c}>{l[c] ?? ''}</td>)}</tr>
            ))}
          </tbody>
        </table>
      </div>
    </Stack>
  );
}
