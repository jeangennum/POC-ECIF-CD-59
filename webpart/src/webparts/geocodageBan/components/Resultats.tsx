import * as React from 'react';
import {
  DefaultButton, Dropdown, Icon, Link, MessageBar, MessageBarType, PrimaryButton, Text
} from '@fluentui/react';
import { type ApiGeocodage, type IEtat, type IReintegration, type ISynthese } from '../services/ApiGeocodage';
import { COULEURS_STATUT, ORDRE_STATUTS, styles } from './styles';

export interface IResultatsProps {
  api: ApiGeocodage;
  etat: IEtat;
  synthese: ISynthese;
  enregistrer?: (nom: string, contenu: Blob) => Promise<string>;
  onNouveau: () => void;
  onSupprime: () => void;
  /** L'Excel complété a été déposé : la web part repasse en suivi du traitement. */
  onReintegration?: () => void;
}

const ICONES: Record<string, string> = {
  'Corrigé par IA': 'Robot', 'À vérifier': 'Warning', 'Non localisé': 'ErrorBadge'
};

const nombre = (n: number): string => n.toLocaleString('fr-FR');
const pct = (n: number): string => `${n.toLocaleString('fr-FR', { maximumFractionDigits: 1 })} %`;

function telechargerBlob(blob: Blob, nom: string): void {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = nom;
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 10000);
}

/** Taux de viabilité d'une proposition IA : nombre + jauge, libellé du niveau (jamais la couleur seule). */
function Viabilite({ valeur, seuils }: { valeur: number; seuils: { appliquee: number; suggestion: number } }): React.ReactElement {
  const niveau = valeur >= seuils.appliquee ? 'élevée' : valeur >= seuils.suggestion ? 'moyenne' : 'faible';
  const couleur = valeur >= seuils.appliquee ? '#257de0' : valeur >= seuils.suggestion ? '#f2a600' : '#8a8886';
  return (
    <span className={styles.viabilite} title={`Viabilité ${niveau} : ${valeur} %`}>
      <span className={styles.jauge}><span style={{ width: `${valeur}%`, background: couleur }} /></span>
      <strong>{valeur} %</strong>
    </span>
  );
}

function nombreOuRien(v: unknown): number | undefined {
  const n = typeof v === 'number' ? v : typeof v === 'string' && v !== '' ? Number(v) : NaN;
  return isNaN(n) ? undefined : n;
}

/** Barre empilée : part de chaque statut dans le fichier (tooltip au survol, étiquettes directes ≥ 8 %). */
function BarreStatuts({ synthese }: { synthese: ISynthese }): React.ReactElement {
  const [survol, setSurvol] = React.useState<{ statut: string; x: number } | undefined>();
  const parts = ORDRE_STATUTS
    .map(s => synthese.par_statut.find(p => p.statut === s))
    .filter((p): p is ISynthese['par_statut'][number] => !!p && p.lignes > 0);
  const actif = survol && parts.find(p => p.statut === survol.statut);
  return (
    <div>
      <div className={styles.barre} role="img"
        aria-label={parts.map(p => `${p.statut} : ${p.lignes} lignes (${pct(p.pourcentage)})`).join(', ')}
        onMouseLeave={() => setSurvol(undefined)}>
        {parts.map(p => (
          <div key={p.statut} className={styles.segment}
            style={{ flex: `${p.lignes} 1 0`, background: COULEURS_STATUT[p.statut] }}
            onMouseMove={e => {
              const boite = (e.currentTarget.parentElement as HTMLElement).getBoundingClientRect();
              setSurvol({ statut: p.statut, x: e.clientX - boite.left });
            }}>
            {p.pourcentage >= 8 ? pct(p.pourcentage) : ''}
          </div>
        ))}
        {actif && survol && (
          <div className={styles.infobulle} style={{ left: survol.x }}>
            <strong>{actif.statut}</strong> · {nombre(actif.lignes)} lignes · {pct(actif.pourcentage)}
          </div>
        )}
      </div>
      <div className={styles.legende}>
        {parts.map(p => (
          <span key={p.statut} className={styles.legendeItem}>
            <span className={styles.pastille} style={{ background: COULEURS_STATUT[p.statut] }} />{p.statut}
          </span>
        ))}
      </div>
    </div>
  );
}

/** Statuts avant / après la réintégration des corrections de l'agent IA. */
function AvantApres({ r }: { r: IReintegration }): React.ReactElement {
  const lignes = ORDRE_STATUTS.filter(s => (r.avant[s] ?? 0) + (r.apres[s] ?? 0) > 0);
  return (
    <div className={styles.defilement}>
      <table className={styles.tableau}>
        <caption className={styles.legendeTableau}>
          Réintégration du {new Date(r.date).toLocaleString('fr-FR')} ({r.fichier_reprise}) :
          {' '}{nombre(r.avec_proposition)} lignes traitées par l&apos;agent sur {nombre(r.lignes_reprise)}.
        </caption>
        <thead>
          <tr><th scope="col">Statut</th><th scope="col" className="nombre">Avant</th>
            <th scope="col" className="nombre">Après</th><th scope="col" className="nombre">Écart</th></tr>
        </thead>
        <tbody>
          {lignes.map(s => {
            const ecart = (r.apres[s] ?? 0) - (r.avant[s] ?? 0);
            return (
              <tr key={s}>
                <td><span className={styles.legendeItem}>
                  <span className={styles.pastille} style={{ background: COULEURS_STATUT[s] }} />{s}
                </span></td>
                <td className="nombre">{nombre(r.avant[s] ?? 0)}</td>
                <td className="nombre"><strong>{nombre(r.apres[s] ?? 0)}</strong></td>
                <td className="nombre">{ecart > 0 ? `+${nombre(ecart)}` : ecart < 0 ? `−${nombre(-ecart)}` : '='}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

export function Resultats(props: IResultatsProps): React.ReactElement {
  const { api, etat, synthese } = props;
  const [info, setInfo] = React.useState<{ type: MessageBarType; texte: React.ReactNode } | undefined>();
  const [filtre, setFiltre] = React.useState<string>('tous');
  const [occupe, setOccupe] = React.useState<string>('');
  const depot = React.useRef<HTMLInputElement>(null);

  const reintegrer = async (f: File | undefined): Promise<void> => {
    if (!f) {
      return;
    }
    if (!/\.xlsx$/i.test(f.name)) {
      setInfo({ type: MessageBarType.error, texte: 'Déposez l’Excel « à reprendre » complété (.xlsx).' });
      return;
    }
    setOccupe('reintegration');
    setInfo(undefined);
    try {
      await api.reintegrer(etat.id, f);
      props.onReintegration?.();
    } catch (e) {
      setInfo({ type: MessageBarType.error, texte: (e as Error).message });
    } finally {
      setOccupe('');
      if (depot.current) {
        depot.current.value = '';
      }
    }
  };

  const reussis = synthese.par_statut.find(p => p.statut === "Réussi à l'adresse");
  const fichiers: Array<{ nom: string; libelle: string; icone: string }> = [
    { nom: synthese.fichiers.excel, libelle: 'Excel complet (synthèse + onglets par statut)', icone: 'ExcelDocument' },
    { nom: synthese.fichiers.csv_norme, libelle: 'CSV pour le SIG (Lambert 93)', icone: 'MapPin' },
    { nom: synthese.fichiers.geojson, libelle: 'GeoJSON (ArcGIS, QGIS)', icone: 'World' }
  ];

  const recuperer = async (nom: string, versSharePoint: boolean): Promise<void> => {
    setOccupe(nom);
    setInfo(undefined);
    try {
      const blob = await api.telecharger(etat.id, nom);
      if (versSharePoint && props.enregistrer) {
        const url = await props.enregistrer(nom, blob);
        setInfo({ type: MessageBarType.success, texte: <>Enregistré dans SharePoint : <Link href={url} target="_blank">{nom}</Link></> });
      } else {
        telechargerBlob(blob, nom);
      }
    } catch (e) {
      setInfo({ type: MessageBarType.error, texte: (e as Error).message });
    } finally {
      setOccupe('');
    }
  };

  const supprimer = async (): Promise<void> => {
    if (!window.confirm('Supprimer définitivement ces résultats du serveur ?')) {
      return;
    }
    try {
      await api.supprimer(etat.id);
      props.onSupprime();
    } catch (e) {
      setInfo({ type: MessageBarType.error, texte: (e as Error).message });
    }
  };

  const seuils = { appliquee: synthese.ia?.seuil_appliquee ?? 75, suggestion: synthese.ia?.seuil_suggestion ?? 40 };
  const avecProposition = (l: ISynthese['a_relire'][number]): boolean =>
    (nombreOuRien(l.viabilite_ia) ?? 0) >= seuils.suggestion;
  const aRelire = synthese.a_relire.filter(l => filtre === 'tous' || l.statut === filtre ||
    (filtre === '__ia' && avecProposition(l)));
  const statutsARelire = Array.from(new Set(synthese.a_relire.map(l => l.statut)));

  return (
    <div>
      <div className={styles.entete}>
        <span className={styles.heros}>{pct(reussis?.pourcentage ?? 0)}</span>
        <Text variant="large">
          des {nombre(synthese.lignes)} lignes de <strong>{synthese.fichier}</strong> localisées à l&apos;adresse exacte
        </Text>
      </div>

      <BarreStatuts synthese={synthese} />

      <div className={styles.tuiles}>
        {ORDRE_STATUTS.map(s => {
          const p = synthese.par_statut.find(x => x.statut === s);
          if (!p || (s === 'Corrigé par IA' && !synthese.reprise_ia)) {
            return null;
          }
          return (
            <div key={s} className={styles.tuile}>
              <span className={styles.tuileTitre}>
                <span className={styles.pastille} style={{ background: COULEURS_STATUT[s] }} />
                {ICONES[s] && <Icon iconName={ICONES[s]} aria-hidden />}{s}
              </span>
              <span className={styles.tuileValeur}>{nombre(p.lignes)}</span>
              <span className={styles.discret}>{pct(p.pourcentage)}</span>
            </div>
          );
        })}
      </div>

      {synthese.qpv_situation && (
        <>
          <Text block className={styles.section}>Quartiers prioritaires (QPV)</Text>
          <div className={styles.tuiles}>
            {Object.keys(synthese.qpv_situation).map((k: string) => ({ k, v: synthese.qpv_situation?.[k] ?? 0 })).map(({ k, v }) => (
              <div key={k} className={styles.tuile}>
                <span className={styles.tuileTitre}>{k}</span>
                <span className={styles.tuileValeur}>{nombre(v)}</span>
              </div>
            ))}
          </div>
        </>
      )}

      {synthese.reprise_ia && synthese.ia && (
        <>
          <Text block className={styles.section}>Reprise par l&apos;IA des adresses non trouvées ou à vérifier</Text>
          <div className={styles.tuiles}>
            {[
              { t: `Corrigées (viabilité ≥ ${synthese.ia.seuil_appliquee} %)`, v: synthese.ia.appliquees },
              { t: 'Suggestions à trancher', v: synthese.ia.suggestions },
              { t: 'Résultat actuel confirmé', v: synthese.ia.confirmations },
              { t: 'Sans proposition viable', v: synthese.ia.sans_proposition }
            ].map(x => (
              <div key={x.t} className={styles.tuile}>
                <span className={styles.tuileTitre}>{x.t}</span>
                <span className={styles.tuileValeur}>{nombre(x.v)}</span>
              </div>
            ))}
          </div>
          {synthese.ia.indisponible > 0 && (
            <MessageBar messageBarType={MessageBarType.warning}>
              L&apos;IA n&apos;a pas pu être jointe : les résultats de la BAN sont conservés sans reprise.
            </MessageBar>
          )}
          <Text block className={styles.discret}>
            Le taux de viabilité combine le score de la BAN sur l&apos;adresse proposée, la ressemblance avec
            l&apos;adresse saisie et la confiance de l&apos;IA. Les corrections restent à valider par un agent.
          </Text>
        </>
      )}

      {synthese.fichiers.a_reprendre && (
        <>
          <Text block className={styles.section}>Reprise des adresses par l&apos;agent IA</Text>
          {etat.erreur_reintegration && (
            <MessageBar messageBarType={MessageBarType.error}>
              La dernière réintégration a échoué ({etat.erreur_reintegration}) : les résultats ci-dessous n&apos;ont pas changé.
            </MessageBar>
          )}
          <ol className={styles.etapesReprise}>
            <li>
              Téléchargez les <strong>{nombre(synthese.a_reprendre?.lignes ?? 0)} adresses à reprendre</strong>
              {' '}({(synthese.a_reprendre?.statuts ?? []).join(', ')}). Le fichier ne contient que les champs
              d&apos;adresse, aucune autre colonne de votre fichier.
              <div className={styles.actions}>
                <DefaultButton iconProps={{ iconName: 'ExcelDocument' }} text="Excel des adresses à reprendre"
                  disabled={!!occupe || !synthese.a_reprendre?.lignes}
                  onClick={() => { recuperer(synthese.fichiers.a_reprendre as string, false).catch(() => undefined); }} />
              </div>
            </li>
            <li>
              Faites-le compléter par l&apos;agent Copilot « Reprise adresses BAN CD59 » (colonnes <code>ia_…</code>).
              Vous pouvez aussi saisir « oui » ou « non » dans <code>validation_agent</code>.
            </li>
            <li>
              Déposez l&apos;Excel complété : chaque proposition est revérifiée par la BAN, puis l&apos;Excel de base
              et les statistiques sont mis à jour.
              <div className={styles.actions}>
                <input ref={depot} type="file" accept=".xlsx" hidden
                  onChange={e => { reintegrer(e.target.files?.[0]).catch(() => undefined); }} />
                <PrimaryButton iconProps={{ iconName: 'Sync' }} text="Déposer l'Excel complété par l'agent"
                  disabled={!!occupe} onClick={() => depot.current?.click()} />
              </div>
            </li>
          </ol>
          {synthese.reintegration && (
            <>
              <div className={styles.tuiles}>
                {[
                  { t: `Corrections appliquées (viabilité ≥ ${seuils.appliquee} %)`, v: synthese.reintegration.appliquees },
                  { t: 'Suggestions à trancher', v: synthese.reintegration.suggestions },
                  { t: 'Refusées par l’agent', v: synthese.reintegration.refusees },
                  { t: 'Sans proposition viable', v: synthese.reintegration.sans_proposition + synthese.reintegration.inexploitables }
                ].map(x => (
                  <div key={x.t} className={styles.tuile}>
                    <span className={styles.tuileTitre}>{x.t}</span>
                    <span className={styles.tuileValeur}>{nombre(x.v)}</span>
                  </div>
                ))}
              </div>
              {synthese.reintegration.non_retrouvees > 0 && (
                <MessageBar messageBarType={MessageBarType.warning}>
                  {nombre(synthese.reintegration.non_retrouvees)} ligne(s) de l&apos;Excel déposé ne correspondent à
                  aucune ligne de ce traitement (lignes déplacées ou fichier d&apos;un autre traitement) : ignorées.
                </MessageBar>
              )}
              <AvantApres r={synthese.reintegration} />
            </>
          )}
        </>
      )}

      <Text block className={styles.section}>Fichiers de résultat</Text>
      {info && <MessageBar messageBarType={info.type} onDismiss={() => setInfo(undefined)}>{info.texte}</MessageBar>}
      <div className={styles.actions}>
        {fichiers.map((f, i) => (
          i === 0
            ? <PrimaryButton key={f.nom} iconProps={{ iconName: f.icone }} text={f.libelle} disabled={!!occupe}
                onClick={() => { recuperer(f.nom, false).catch(() => undefined); }} />
            : <DefaultButton key={f.nom} iconProps={{ iconName: f.icone }} text={f.libelle} disabled={!!occupe}
                onClick={() => { recuperer(f.nom, false).catch(() => undefined); }} />
        ))}
        {props.enregistrer && (
          <DefaultButton iconProps={{ iconName: 'SharepointLogo' }} text="Enregistrer l'Excel dans SharePoint"
            disabled={!!occupe} onClick={() => { recuperer(synthese.fichiers.excel, true).catch(() => undefined); }} />
        )}
      </div>

      {synthese.a_relire.length > 0 && (
        <>
          <Text block className={styles.section}>
            À relire ({nombre(synthese.a_relire.length)}{synthese.a_relire.length >= 500 ? ' premières' : ''} lignes)
          </Text>
          <Dropdown label="Afficher" selectedKey={filtre} className={styles.choixLarge}
            options={[{ key: 'tous', text: 'Tous les statuts à relire' },
              ...(synthese.reprise_ia ? [{ key: '__ia', text: 'Avec une proposition de l’IA' }] : []),
              ...statutsARelire.map(s => ({ key: s, text: s }))]}
            onChange={(_, o) => o && setFiltre(String(o.key))} />
          <div className={styles.defilement}>
            <table className={styles.tableau}>
              <caption className={styles.legendeTableau}>
                Les corrections de l&apos;IA ont été confirmées par la BAN mais doivent être validées par un agent
                (onglet « Corrigés par IA » de l&apos;Excel).
              </caption>
              <thead>
                <tr><th scope="col" className="nombre">Ligne</th><th scope="col">Statut</th><th scope="col">Adresse saisie</th>
                  <th scope="col">Adresse retenue</th>
                  {synthese.reprise_ia && <th scope="col">Propositions de l&apos;IA (viabilité)</th>}
                  <th scope="col">Explication</th></tr>
              </thead>
              <tbody>
                {aRelire.slice(0, 200).map((l, i) => (
                  <tr key={i}>
                    <td className="nombre">{l.ligne_excel ?? ''}</td>
                    <td><span className={styles.legendeItem}>
                      <span className={styles.pastille} style={{ background: COULEURS_STATUT[l.statut] }} />{l.statut}
                    </span></td>
                    <td>{l.adresse_initiale}</td>
                    <td>{l.adresse_geocodee || <span className={styles.discret}>—</span>}</td>
                    {synthese.reprise_ia && (
                      <td>
                        {[[l.proposition_ia, l.viabilite_ia], [l.proposition_ia_2, l.viabilite_ia_2],
                          [l.proposition_ia_3, l.viabilite_ia_3]]
                          .map(([p, v], j) => ({ p: p as string | null | undefined, v: nombreOuRien(v), j }))
                          .filter(x => x.p && x.v !== undefined)
                          .map(x => (
                            <div key={x.j} className={styles.proposition}>
                              <Viabilite valeur={x.v as number} seuils={seuils} /><span>{x.p}</span>
                            </div>
                          ))}
                        {!l.proposition_ia && <span className={styles.discret}>—</span>}
                      </td>
                    )}
                    <td className={styles.discret}>{l.decision_ia ? <><strong>{l.decision_ia}</strong><br /></> : null}
                      {l.explication_ia || l.motif}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}

      {synthese.motifs.length > 0 && (
        <>
          <Text block className={styles.section}>Motifs les plus fréquents</Text>
          <div className={styles.defilement}>
            <table className={styles.tableau}>
              <thead><tr><th scope="col">Statut</th><th scope="col">Motif</th><th scope="col" className="nombre">Lignes</th></tr></thead>
              <tbody>
                {synthese.motifs.slice(0, 10).map((m, i) => (
                  <tr key={i}><td>{m.statut}</td><td>{m.motif}</td><td className="nombre">{nombre(m.lignes)}</td></tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}

      <div className={styles.actions}>
        <DefaultButton iconProps={{ iconName: 'Upload' }} text="Géocoder un autre fichier" onClick={props.onNouveau} />
        <DefaultButton iconProps={{ iconName: 'Delete' }} text="Supprimer ces résultats du serveur"
          onClick={() => { supprimer().catch(() => undefined); }} />
      </div>
    </div>
  );
}
