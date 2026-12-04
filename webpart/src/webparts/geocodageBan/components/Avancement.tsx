import * as React from 'react';
import {
  DefaultButton, Dialog, DialogFooter, DialogType, MessageBar, MessageBarType, PrimaryButton, Text
} from '@fluentui/react';
import { type IEtat, type IEtapeAvancement } from '../services/ApiGeocodage';
import { styles } from './styles';

const nf = new Intl.NumberFormat('fr-FR');

/** 75 -> « 1 min 15 s » ; 4000 -> « 1 h 07 ». */
export function dureeLisible(s: number): string {
  if (s < 60) {
    return `${Math.max(1, Math.round(s))} s`;
  }
  if (s < 3600) {
    const m = Math.floor(s / 60);
    const r = Math.round(s % 60);
    return r ? `${m} min ${r} s` : `${m} min`;
  }
  const h = Math.floor(s / 3600);
  return `${h} h ${('0' + Math.round((s % 3600) / 60)).slice(-2)}`;
}

/** Temps restant arrondi, pour ne pas donner une fausse précision. */
function resteLisible(s: number): string {
  if (s < 45) {
    return 'moins d’une minute';
  }
  if (s < 3600) {
    return `environ ${Math.max(1, Math.round(s / 60))} min`;
  }
  return `environ ${dureeLisible(Math.round(s / 300) * 300)}`;
}

const SYMBOLES: Record<IEtapeAvancement['etat'], string> = {
  fait: '✓', en_cours: '●', a_venir: '○', 'sans objet': '–'
};

const CLASSES_ETAPE: Record<IEtapeAvancement['etat'], string> = {
  fait: styles.etape_fait, en_cours: styles.etape_en_cours, a_venir: styles.etape_a_venir,
  'sans objet': styles.etape_sans_objet
};

interface IAvancementProps {
  etat: IEtat;
  onArreter: () => Promise<void>;
  onRetour: () => void;
}

/** Suivi détaillé d'un traitement : pourcentage du travail réel, étape, compteurs, temps restant, arrêt. */
export function Avancement({ etat, onArreter, onRetour }: IAvancementProps): React.ReactElement {
  const [confirmation, setConfirmation] = React.useState<boolean>(false);
  const [arret, setArret] = React.useState<boolean>(false);
  const a = etat.avancement;
  const pct = Math.min(100, Math.max(0, a?.pourcentage ?? 0));
  const enAttente = etat.statut === 'en_attente';
  const reintegration = etat.operation === 'reintegration';
  const compteur = a?.total && a.total > 1
    ? `${nf.format(Math.min(a.fait ?? 0, a.total))} / ${nf.format(a.total)} ${a.unite ?? ''}`.trim() : '';

  const arreter = async (): Promise<void> => {
    setArret(true);
    try {
      await onArreter();
    } finally {
      setArret(false);
      setConfirmation(false);
    }
  };

  return (
    <div className={styles.avancement}>
      <div className={styles.avancementEntete}>
        <Text variant="mediumPlus" className={styles.avancementFichier}>
          {reintegration ? 'Réintégration des corrections — ' : ''}{etat.fichier}
        </Text>
        <span className={styles.avancementPct} aria-hidden="true">{enAttente ? '' : `${Math.floor(pct)} %`}</span>
      </div>
      <div className={styles.piste} role="progressbar" aria-valuemin={0} aria-valuemax={100}
        aria-valuenow={Math.floor(pct)} aria-valuetext={`${Math.floor(pct)} % — ${a?.etape ?? ''}`}
        aria-label="Avancement du géocodage">
        <div className={`${styles.remplissage} ${enAttente ? styles.attente : ''}`}
          style={{ width: enAttente ? '100%' : `${Math.max(pct, 1)}%` }} />
      </div>
      <div className={styles.avancementLigne}>
        <span>
          <strong>{enAttente ? 'En file d’attente' : a?.etape ?? ''}</strong>
          {compteur && <span className={styles.discret}> · {compteur}</span>}
        </span>
        <span className={styles.discret}>
          {a?.ecoule_s ? `écoulé ${dureeLisible(a.ecoule_s)}` : ''}
          {a?.reste_s ? ` · reste ${resteLisible(a.reste_s)}` : (a?.ecoule_s && pct < 100 ? ' · estimation en cours…' : '')}
        </span>
      </div>
      {(a?.nb_onglets ?? 1) > 1 && a?.onglet && (
        <Text block className={styles.discret}>Onglet {a.no_onglet} / {a.nb_onglets} : {a.onglet}</Text>
      )}
      {a?.trouvees !== undefined && a?.trouvees !== null && (
        <Text block className={styles.discret}>
          {nf.format(a.trouvees)} adresse{a.trouvees > 1 ? 's' : ''} distincte{a.trouvees > 1 ? 's' : ''} déjà
          trouvée{a.trouvees > 1 ? 's' : ''} à l&apos;adresse{(a.nb_onglets ?? 1) > 1 ? ' dans cet onglet' : ''}
        </Text>
      )}

      {a?.etapes && a.etapes.length > 0 && (
        <ol className={styles.listeEtapes} aria-label="Étapes du traitement">
          {a.etapes.map(e => (
            <li key={e.code} className={CLASSES_ETAPE[e.etat]}
              aria-current={e.etat === 'en_cours' ? 'step' : undefined}>
              <span className={styles.symbole} aria-hidden="true">{SYMBOLES[e.etat]}</span>
              <span>{e.libelle}</span>
              {e.etat === 'fait' && e.elements ? (
                <span className={styles.discret}> · {nf.format(e.elements)} {e.unite}</span>
              ) : null}
              {e.etat === 'sans objet' && <span className={styles.discret}> · rien à faire</span>}
            </li>
          ))}
        </ol>
      )}

      {etat.interrompu && (
        <MessageBar messageBarType={MessageBarType.warning} isMultiline>
          Le serveur ne donne plus de nouvelles de ce traitement depuis plus de 10 minutes : il a probablement été
          interrompu (redémarrage du service). Arrêtez-le, puis relancez le fichier.
        </MessageBar>
      )}

      <Text block className={styles.discret}>
        Vous pouvez fermer cette page : le traitement continue sur le serveur et vous le retrouverez dans
        « Mes traitements récents ».
      </Text>
      <div className={styles.actions}>
        <DefaultButton text="Arrêter le traitement"
          className={styles.boutonArret} onClick={() => setConfirmation(true)} disabled={arret} />
        <DefaultButton text="Retour" onClick={onRetour} />
      </div>

      <Dialog hidden={!confirmation} onDismiss={() => setConfirmation(false)}
        dialogContentProps={{
          type: DialogType.normal,
          title: reintegration ? 'Arrêter la réintégration ?' : 'Arrêter le géocodage ?',
          subText: reintegration
            ? 'L’Excel de base et les statistiques restent tels qu’avant la réintégration.'
            : 'Le travail déjà fait est perdu et le fichier déposé est effacé du serveur. Il faudra le redéposer pour relancer.'
        }}>
        <DialogFooter>
          <PrimaryButton text={arret ? 'Arrêt…' : 'Arrêter'} onClick={() => { arreter().catch(() => undefined); }}
            disabled={arret} />
          <DefaultButton text="Continuer le traitement" onClick={() => setConfirmation(false)} />
        </DialogFooter>
      </Dialog>
    </div>
  );
}
