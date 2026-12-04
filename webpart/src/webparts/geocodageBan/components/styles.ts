import { mergeStyleSets } from '@fluentui/react';

/**
 * Couleurs des statuts : palette catégorielle validée (ordre fixe, contrôle
 * daltonisme), mode clair. Chaque statut est aussi écrit en toutes lettres et
 * chiffré dans une tuile : la couleur ne porte jamais seule l'information.
 */
export const COULEURS_STATUT: Record<string, string> = {
  "Réussi à l'adresse": '#257de0',
  'À la rue': '#00b894',
  'Commune / lieu-dit': '#6a4ce2',
  'Corrigé par IA': '#ee7fac',
  'À vérifier': '#f2a600',
  'Non localisé': '#ec4647'
};

export const ORDRE_STATUTS = Object.keys(COULEURS_STATUT);

const TEXTE = '#191919';
const TEXTE_2 = '#5c5c5c';
const BORD = '#e1e1e1';

export const styles = mergeStyleSets({
  racine: { color: TEXTE, fontFamily: 'inherit', maxWidth: 1100 },
  titre: { margin: '0 0 12px', fontWeight: 600 },
  sousTitre: { margin: '8px 0 4px', fontWeight: 600 },
  discret: { color: TEXTE_2 },
  zoneDepot: {
    border: `2px dashed #8a8886`, borderRadius: 8, padding: '40px 24px', textAlign: 'center', cursor: 'pointer',
    background: '#faf9f8', transition: 'background 120ms, border-color 120ms',
    selectors: { ':hover, :focus-visible': { borderColor: '#0f6cbd', background: '#f3f8fd', outline: 'none' } }
  },
  zoneDepotActive: { borderColor: '#0f6cbd', background: '#e8f1fb' },
  historique: { margin: '4px 0 8px', paddingLeft: 18, lineHeight: '1.9' },
  choix: { minWidth: 180 },
  choixLarge: { minWidth: 300 },
  defilement: { overflowX: 'auto' },
  tableau: {
    borderCollapse: 'collapse', fontSize: 13, width: '100%',
    selectors: {
      'th, td': { borderBottom: `1px solid ${BORD}`, padding: '6px 10px', textAlign: 'left', verticalAlign: 'top' },
      th: { fontWeight: 600, color: TEXTE_2, background: '#faf9f8' },
      'td.nombre, th.nombre': { textAlign: 'right', fontVariantNumeric: 'tabular-nums' }
    }
  },
  legendeTableau: { textAlign: 'left', color: TEXTE_2, padding: '0 0 6px', fontSize: 13 },
  // --- Résultats ---
  entete: { display: 'flex', alignItems: 'baseline', gap: 16, flexWrap: 'wrap', margin: '28px 0 16px' },
  heros: { fontSize: 44, fontWeight: 600, lineHeight: 1.15, fontVariantNumeric: 'tabular-nums' },
  tuiles: { display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(160px, 1fr))', gap: 12, margin: '16px 0' },
  tuile: {
    border: `1px solid ${BORD}`, borderRadius: 8, padding: '10px 12px', background: '#fff',
    display: 'flex', flexDirection: 'column', gap: 2
  },
  tuileTitre: { display: 'flex', alignItems: 'center', gap: 6, fontSize: 13, color: TEXTE_2 },
  pastille: { width: 10, height: 10, borderRadius: 3, flex: '0 0 auto' },
  tuileValeur: { fontSize: 24, fontWeight: 600, fontVariantNumeric: 'tabular-nums' },
  barre: { display: 'flex', height: 28, gap: 2, margin: '8px 0 6px', position: 'relative' },
  segment: {
    height: '100%', minWidth: 3, display: 'flex', alignItems: 'center', justifyContent: 'center',
    color: '#fff', fontSize: 12, fontWeight: 600, cursor: 'default',
    selectors: { ':first-child': { borderRadius: '4px 0 0 4px' }, ':last-child': { borderRadius: '0 4px 4px 0' },
      ':hover': { filter: 'brightness(0.92)' } }
  },
  infobulle: {
    position: 'absolute', top: 34, transform: 'translateX(-50%)', background: '#fff', color: TEXTE,
    border: `1px solid ${BORD}`, borderRadius: 6, padding: '6px 10px', fontSize: 12, whiteSpace: 'nowrap',
    boxShadow: '0 4px 12px rgba(0,0,0,.12)', pointerEvents: 'none', zIndex: 2
  },
  legende: { display: 'flex', flexWrap: 'wrap', gap: '4px 16px', fontSize: 12, color: TEXTE_2, margin: '0 0 8px' },
  legendeItem: { display: 'flex', alignItems: 'center', gap: 6 },
  actions: { display: 'flex', flexWrap: 'wrap', gap: 8, margin: '8px 0 16px' },
  section: { margin: '20px 0 8px', fontWeight: 600 },
  viabilite: { display: 'inline-flex', alignItems: 'center', gap: 6, minWidth: 92, fontVariantNumeric: 'tabular-nums' },
  jauge: {
    width: 44, height: 6, borderRadius: 3, background: BORD, overflow: 'hidden', display: 'inline-block',
    selectors: { '> span': { display: 'block', height: '100%', borderRadius: 3 } }
  },
  proposition: { display: 'flex', gap: 8, alignItems: 'baseline', padding: '2px 0' },
  etapesReprise: { margin: '4px 0 8px', paddingLeft: 20, lineHeight: '1.5', selectors: { '> li': { marginBottom: 6 } } },
  // --- Avancement ---
  avancement: { display: 'flex', flexDirection: 'column', gap: 8, maxWidth: 760 },
  avancementEntete: { display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', gap: 16 },
  avancementFichier: { fontWeight: 600, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' },
  avancementPct: { fontSize: 28, fontWeight: 600, fontVariantNumeric: 'tabular-nums', color: '#0f6cbd' },
  piste: { height: 10, borderRadius: 5, background: '#edebe9', overflow: 'hidden' },
  remplissage: {
    height: '100%', borderRadius: 5, background: '#0f6cbd', transition: 'width 1.8s linear',
    '@media (prefers-reduced-motion: reduce)': { transition: 'none' }
  },
  attente: {
    background: 'repeating-linear-gradient(135deg, #c7e0f4 0 10px, #deecf9 10px 20px)',
    backgroundSize: '28px 100%'
  },
  avancementLigne: {
    display: 'flex', justifyContent: 'space-between', flexWrap: 'wrap', gap: '2px 16px',
    fontVariantNumeric: 'tabular-nums'
  },
  listeEtapes: {
    listStyle: 'none', margin: '6px 0 4px', padding: '10px 14px', border: `1px solid ${BORD}`, borderRadius: 8,
    display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(320px, 1fr))', gap: '4px 24px', fontSize: 13,
    lineHeight: '1.6', fontVariantNumeric: 'tabular-nums'
  },
  symbole: { display: 'inline-block', width: 18, fontWeight: 600 },
  etape_fait: { color: TEXTE, selectors: { '> span:first-child': { color: '#107c10' } } },
  etape_en_cours: { fontWeight: 600, color: '#0f6cbd' },
  etape_a_venir: { color: TEXTE_2 },
  etape_sans_objet: { color: '#8a8886' },
  boutonArret: {
    color: '#a4262c', borderColor: '#a4262c',
    selectors: { ':hover': { color: '#fff', background: '#a4262c', borderColor: '#a4262c' },
      ':hover .ms-Button-icon': { color: '#fff' }, '.ms-Button-icon': { color: '#a4262c' } }
  },
  lienAction: { marginLeft: 10, fontSize: 13 }
});
