#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Geocodage BAN d'un fichier Excel d'adresses, avec restructuration, controle
de precision et relances automatiques.

API : par defaut la Geoplateforme IGN (https://data.geopf.fr/geocodage),
qui remplace api-adresse.data.gouv.fr (meme moteur, memes parametres).
Limite IGN : 50 requetes/s par IP ; le script reste sous 25 req/s.

Dependances : pandas, openpyxl (presents dans ArcGIS Pro). Aucune dependance
a arcpy : le script tourne aussi en Python standard.
Usage : python geocodage_ban.py [fichier.xlsx] [--api ban|ign] [--max N]
        [--ia] [--qpv contours_qpv.geojson] [--progression avancement.json]
        [--colonnes-adresse "Adresse 1" "Adresse 2"] [--colonne-cp CP]
        [--colonne-insee INSEE] [--colonne-commune Ville] [--analyse]

  --ia           passe 6 : reprise par IA (Claude) des adresses non trouvees au
                 numero ; voir ia_reprise.py pour la configuration.
  --qpv          croisement avec les contours QPV (dans le QPV / a moins de 500 m).
  --progression  fichier JSON mis a jour pendant le traitement (web part).
  --analyse      lit le fichier, detecte les colonnes et s'arrete (JSON sur stdout).
"""

from pathlib import Path
from collections import Counter
import argparse
import csv
import datetime
import difflib
import html
import io
import json
import math
import os
import re
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed

print("Chargement des modules (pandas)...", flush=True)
import pandas as pd  # noqa: E402

# =============================================================================
# PARAMETRES
# =============================================================================

# >>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>
# SEULE LIGNE A MODIFIER : chemin complet du fichier Excel a geocoder.
FICHIER_EXCEL = r"C:\Users\JeanSaindrenan\Downloads\test_geocodage_BAN_degueulasse.xlsx"
# <<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<

# Les resultats sont ecrits dans un dossier "resultats_geocodage" cree a cote
# du fichier Excel.

# Reglages facultatifs (laisser None = detection automatique) :
FEUILLE_ENTREE = None          # nom de l'onglet, ex. "Localisation géographique"
COLONNES_ADRESSE = None        # ex. ["Adresse ligne 1", "Adresse ligne 2"] ou ["N°", "Libellé de la voie"]
COLONNE_CODE_POSTAL = None     # ex. "Code postal"
COLONNE_CODE_INSEE = None      # ex. "code INSEE commune"
COLONNE_COMMUNE = None         # ex. "Commune"

# Dossier des resultats (facultatif). Par defaut :
# Documents\Resultats_geocodage\<nom du fichier traite>\
DOSSIER_RESULTATS = None

FICHIER_ENTREE = Path(FICHIER_EXCEL)

APIS = {
    "ign": {"search": "https://data.geopf.fr/geocodage/search",
            "csv": "https://data.geopf.fr/geocodage/search/csv"},
    "ban": {"search": "https://api-adresse.data.gouv.fr/search/",
            "csv": "https://api-adresse.data.gouv.fr/search/csv/"},
}
API = "ign"

TAILLE_LOT_CSV = 5000          # lignes par envoi CSV
TIMEOUT = 300
NB_TENTATIVES = 4
PAUSE_REESSAI = 3
REQ_PAR_SECONDE = int(os.environ.get("GEOCODAGE_REQ_PAR_SECONDE", "40"))  # limite IGN = 50/s par IP
# (sur serveur, plusieurs traitements simultanes partagent la meme IP : baisser la valeur)
# Chaque requete attend ~0,2 s la reponse de la Geoplateforme : il faut assez de requetes
# en vol pour atteindre REQ_PAR_SECONDE (16 x 5 req/s = 80 > 40).
NB_THREADS = int(os.environ.get("GEOCODAGE_THREADS", "16"))

# Criteres conservateurs d'une localisation au numero (script d'origine).
SEUIL_SCORE_BAN = 0.75
SEUIL_SIMILARITE_VOIE = 0.78
# Une adresse au bon numero dans une voie tres ressemblante mais avec un
# score plus faible reste "a l'adresse" mais marquee "a verifier".
SEUIL_SCORE_MIN = 0.45
SEUIL_SIMILARITE_MIN = 0.70
# Reprise IA : taux de viabilite (0-100) d'une proposition confirmee par la BAN.
#   >= SEUIL_IA_APPLIQUEE : la proposition remplace le resultat (statut "Corrige par IA", a valider) ;
#   >= SEUIL_IA_SUGGESTION : proposee a l'agent sans toucher au resultat ;
#   en dessous : ignoree.
SEUIL_IA_APPLIQUEE = int(os.environ.get("GEOCODAGE_IA_SEUIL_APPLIQUEE", "75"))
SEUIL_IA_SUGGESTION = int(os.environ.get("GEOCODAGE_IA_SEUIL_SUGGESTION", "40"))
# Deux propositions a moins de ECART_IA_AMBIGU points : l'IA ne tranche pas seule.
ECART_IA_AMBIGU = int(os.environ.get("GEOCODAGE_IA_ECART_AMBIGU", "10"))

# Codes historiques / associes (repris du script d'origine).
# Anciens codes INSEE (communes associees / fusionnees) -> code actuel (verifie BAN).
ALIASES_COMMUNES = {"59540": "59183",   # Saint-Pol-sur-Mer -> Dunkerque
                    "59248": "59183",   # Fort-Mardyck -> Dunkerque
                    "59355": "59350",   # Lomme -> Lille
                    "59298": "59350"}   # Hellemmes -> Lille
# Anciennes communes / communes associees ecrites en toutes lettres dans les
# fichiers (absentes de la recherche de communes de la BAN) -> code INSEE.
COMMUNES_ASSOCIEES = {
    "LOMME": "59350", "HELLEMMES": "59350", "HELLEMMES LILLE": "59350", "LILLE LOMME": "59350",
    "SAINT POL SUR MER": "59183", "ST POL SUR MER": "59183", "MALO LES BAINS": "59183",
    "ROSENDAEL": "59183", "PETITE SYNTHE": "59183", "FORT MARDYCK": "59183", "MARDYCK": "59183",
    "COUDEKERQUE VILLAGE": "59588", "TETEGHEM": "59588",
    "BERMERIES": "59006",
}
# Rayon de recherche quand l'adresse n'existe pas dans la commune indiquee.
RAYON_VOISIN_KM = 15

# Passe 6 : reprise par IA des adresses non localisees au numero (--ia).
REPRISE_IA = False
# Reprise externe (agent IA sur l'Excel "a reprendre") : statuts exportes, et voies BAN
# proches calculees pour aider l'agent (0 = ne pas les calculer).
STATUTS_REPRISE = ["À vérifier", "Commune / lieu-dit", "À la rue", "Non localisé"]
VOIES_REPRISE_MAX = int(os.environ.get("GEOCODAGE_VOIES_REPRISE_MAX", "3000"))
# Croisement QPV (--qpv contours.geojson) : rayon en metres.
FICHIER_QPV = None
RAYON_QPV = 500

QUALITE = {
    "housenumber": "à l'adresse",
    "street": "à la rue",
    "locality": "au lieu-dit",
    "municipality": "à la commune",
    None: "non localisé",
}

# =============================================================================
# OUTILS GENERAUX (repris du script d'origine)
# =============================================================================

FICHIER_JOURNAL = None


class Avancement:
    """Progression globale (0 -> 100 %) : console et fichier JSON (--progression, web part).

    Le pourcentage suit le TRAVAIL reel et non un decoupage fixe par etape : chaque etape
    pese (nombre d'elements a traiter) x (duree moyenne d'un element, mesuree sur la
    Geoplateforme a 40 req/s). Les etapes pas encore commencees sont estimees d'apres le
    nombre d'adresses encore non trouvees, et l'estimation est remplacee par le compte
    reel des que l'etape demarre. Le temps restant suit la vitesse observee."""
    # code, libelle, secondes par element, unite affichee
    ETAPES = [("communes", "Vérification des communes", 0.25, "requêtes"),
              ("structuration", "Analyse des adresses", 0.004, "lignes"),
              ("passe1", "Passe 1 : géocodage en lot", 0.005, "adresses"),
              ("passe2", "Passe 2 : variantes d'écriture", 0.008, "requêtes"),
              ("passe3", "Passe 3 : recherche fine", 0.07, "adresses"),
              ("types", "Contrôle des types de voie", 0.15, "adresses"),
              ("passe4", "Passe 4 : centre de commune", 0.09, "adresses"),
              ("passe5", "Passe 5 : communes voisines", 0.3, "adresses"),
              ("passe6", "Passe 6 : reprise par IA", 0.6, "adresses"),
              ("voies", "Voies BAN proches pour l'agent IA", 0.15, "adresses"),
              ("restitution", "Mise en forme des résultats", 0.0015, "lignes")]
    PART_ECRITURE = 3.0     # % reserves a l'ecriture finale des fichiers (tous onglets)

    def __init__(self):
        self.total_lignes, self.base, self.lignes = 1, 0, 0
        self.onglet, self.t0, self.dernier, self.affiche = "", time.time(), 0.0, False
        self.pct = 0.0
        self.fichier = None        # suivi JSON (--progression)
        self.dernier_fichier = 0.0
        self.no_onglet, self.nb_onglets = 0, 1
        self.ia, self.voies_max = False, 0
        self._reset_onglet()

    def _reset_onglet(self):
        self.unites = {}           # etape -> nombre reel d'elements (etape commencee)
        self.prevu = {}            # etape -> nombre prevu (etape a venir)
        self.restants = None       # adresses pas encore trouvees a l'adresse
        self.trouvees = None
        self.courante, self.fait, self.total = None, 0, 0

    # ---- estimation --------------------------------------------------------------
    def _estimation(self, code):
        if code in self.prevu:
            return self.prevu[code]
        n = self.lignes
        # Estimations volontairement prudentes (plutot trop que pas assez) : la barre peut
        # accelerer en fin de traitement, mais ne reste pas figee.
        r = self.restants if self.restants is not None else 0.5 * n
        est = {"communes": 0.05 * n, "structuration": n, "passe1": n, "passe2": 2.5 * r, "passe3": 0.9 * r, "types": 0.1 * r,
               "passe4": 0.2 * r, "passe5": 0.2 * r, "passe6": 0.4 * r if self.ia else 0,
               "voies": min(0.4 * r, self.voies_max), "restitution": n}
        return est[code]

    def _fraction_onglet(self):
        """Part du travail de l'onglet deja faite (0-1), en secondes estimees."""
        if not self.courante:
            return 0.0
        codes = [e[0] for e in self.ETAPES]
        k = codes.index(self.courante)
        fait = total = 0.0
        for j, (code, _, cout, _) in enumerate(self.ETAPES):
            if j < k:
                s = cout * self.unites.get(code, 0)        # etape passee (0 si sautee)
                fait += s
            elif j == k:
                s = cout * max(self.total, 1)
                fait += cout * min(self.fait, self.total)
            else:
                s = cout * self._estimation(code)
            total += s
        return fait / total if total else 0.0

    def _recalculer(self):
        lignes = (self.base + self.lignes * self._fraction_onglet()) / self.total_lignes
        pct = (100 - self.PART_ECRITURE) * lignes
        self.pct = max(self.pct, min(pct, 100 - self.PART_ECRITURE))   # jamais en arriere

    # ---- API appelee par le moteur ---------------------------------------------------
    def debut(self, total_lignes, nb_onglets=1):
        self.total_lignes, self.t0, self.nb_onglets = max(total_lignes, 1), time.time(), max(nb_onglets, 1)

    def onglet_debut(self, nom, n):
        self.onglet, self.lignes = nom, n
        self.no_onglet += 1
        self._reset_onglet()

    def onglet_fin(self):
        self.base += self.lignes
        self.lignes = 0
        self._reset_onglet()

    def prevoir(self, etape, unites):
        """Nombre d'elements connu a l'avance pour une etape a venir."""
        self.prevu[etape] = unites

    def bilan(self, restants, trouvees=None):
        """Adresses encore non trouvees apres une passe (affine l'estimation des suivantes)."""
        self.restants = restants
        if trouvees is not None:
            self.trouvees = trouvees

    def phase(self, libelle, pct, fait=0, total=0, force=True):
        """Phase hors geocodage (reintegration, ecriture des fichiers) : pourcentage direct."""
        self.pct = max(self.pct, min(pct, 99.5))
        self.courante, self.fait, self.total = None, fait, total
        self.ecrire_fichier(libelle, fait, total, force)

    def effacer(self):
        if self.affiche:
            sys.stdout.write("\r" + " " * 118 + "\r")
            self.affiche = False

    def _reste_s(self):
        ecoule = time.time() - self.t0
        if self.pct < 3 or ecoule < 10:
            return None                    # trop tot pour une estimation fiable
        return round(ecoule * (100 - self.pct) / self.pct)

    def _etapes_json(self):
        if not self.courante:
            return []
        codes = [e[0] for e in self.ETAPES]
        k = codes.index(self.courante)
        out = []
        for j, (code, libelle, _, unite) in enumerate(self.ETAPES):
            if code == "passe6" and not self.ia or code == "voies" and not self.voies_max:
                continue
            if j < k:
                etat = "fait" if self.unites.get(code) else "sans objet"
            elif j == k:
                etat = "en_cours"
            else:
                etat = "a_venir"
            out.append({"code": code, "libelle": libelle, "etat": etat,
                        "elements": self.unites.get(code) if j <= k else None, "unite": unite})
        return out

    def ecrire_fichier(self, libelle, fait=0, total=0, force=False, termine=False):
        if not self.fichier:
            return
        maintenant = time.time()
        if not force and maintenant - self.dernier_fichier < 1.0:
            return
        self.dernier_fichier = maintenant
        unite = next((e[3] for e in self.ETAPES if e[0] == self.courante), "")
        etat = {"pourcentage": 100.0 if termine else round(self.pct, 1), "etape": libelle,
                "onglet": self.onglet, "no_onglet": self.no_onglet, "nb_onglets": self.nb_onglets,
                "fait": fait, "total": total, "unite": unite,
                "lignes": self.total_lignes, "trouvees": self.trouvees,
                "etapes": [] if termine else self._etapes_json(),
                "ecoule_s": round(maintenant - self.t0),
                "reste_s": None if termine else self._reste_s(),
                "maj": maintenant}
        tmp = self.fichier.with_suffix(".tmp")
        tmp.write_text(json.dumps(etat, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.fichier)

    def maj(self, etape, fait=0, total=1, force=False):
        if etape != self.courante:
            force = True                   # nouvelle etape : publiee tout de suite
        self.courante, self.fait, self.total = etape, fait, total
        self.unites[etape] = total
        self.prevu.pop(etape, None)
        self._recalculer()
        libelle = next(e[1] for e in self.ETAPES if e[0] == etape)
        self.ecrire_fichier(libelle, fait, total, force)
        maintenant = time.time()
        if not force and maintenant - self.dernier < 0.5:
            return
        self.dernier = maintenant
        reste = self._reste_s()
        reste = f" reste ~{reste / 60:.0f} min" if reste else ""
        barre = "#" * int(self.pct / 5) + "." * (20 - int(self.pct / 5))
        texte = (f"[{barre}] {self.pct:5.1f} %  {self.onglet[:20]} | {libelle} "
                 f"{fait}/{total}{reste}")
        sys.stdout.write("\r" + texte[:118].ljust(118))
        sys.stdout.flush()
        self.affiche = True


AVANCEMENT = Avancement()


def journal(message):
    texte = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {message}"
    AVANCEMENT.effacer()
    print(texte, flush=True)
    if FICHIER_JOURNAL:
        with FICHIER_JOURNAL.open("a", encoding="utf-8") as f:
            f.write(texte + "\n")


def txt(v):
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


def sans_accents(s):
    s = s.replace("œ", "oe").replace("Œ", "OE").replace("æ", "ae").replace("Æ", "AE")
    s = unicodedata.normalize("NFKD", s)
    return "".join(c for c in s if not unicodedata.combining(c))


# --- Reparation du texte des cellules (fichiers "sales") ---------------------
_INVISIBLES = re.compile(r"[\u200b\u200c\u200d\u2060\ufeff]")
# Export DOS/CP850 relu en Windows-1252 : "G‚n‚ral" -> "Général".
_CP850 = {"‚": "é", "Š": "è", "ˆ": "ê", "…": "à", "‡": "ç", "“": "ô", "—": "ù",
          "ƒ": "â", "‹": "ï", "Œ": "î", "‰": "ë", "–": "û", "”": "ö", "„": "ä", "": "ü"}
_RE_CP850 = re.compile(r"(?<=[A-Za-z])[" + "".join(_CP850) + r"](?=[A-Za-z])")
_RE_LIEN = re.compile(r'^=\s*(?:HYPERLINK|LIEN_HYPERTEXTE)\(\s*"[^"]*"\s*[;,]\s*"([^"]*)"\s*\)$', re.I)
ERREURS_EXCEL = {"#N/A", "#NA", "#N/D", "#VALUE!", "#VALEUR!", "#REF!", "#DIV/0!", "#NAME?", "#NOM?",
                 "#NUM!", "#NULL!", "#NUL!", "N/A", "NAN", "NONE", "NULL"}


def _demojibake(s):
    """UTF-8 relu en Latin-1 / Windows-1252 : "RÃ©PUBLIQUE" -> "RéPUBLIQUE"."""
    if not re.search(r"[ÃÂ]", s):
        return s
    try:
        return s.encode("cp1252").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        pass

    def paire(m):
        try:
            return m.group(0).encode("cp1252").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            return m.group(0)
    return re.sub(r"[ÃÂ][\x80-\xbf\u0152\u0153\u0160\u0161\u0178\u017d\u017e\u0192\u02c6\u02dc\u2013-\u203a\u20ac\u2122]", paire, s)


def reparer_texte(v):
    """Nettoie une cellule texte : caracteres invisibles, espaces insecables,
    retours a la ligne, pleine chasse, entites HTML, encodages casses, emojis,
    formules LIEN_HYPERTEXTE, valeurs d'erreur Excel."""
    if not isinstance(v, str):
        return v
    s = unicodedata.normalize("NFKC", v)
    s = _INVISIBLES.sub(" ", s).replace("\u00ad", "")
    if "&" in s and ";" in s:
        s = html.unescape(s)
    s = _demojibake(s)
    s = _RE_CP850.sub(lambda m: _CP850[m.group(0)], s)
    m = _RE_LIEN.match(s.strip())
    if m:
        s = m.group(1)
    s = re.sub(r"-[ \t]*[\r\n]+\s*", "-", s)          # "BEAUVOIS-EN-\nCAMBRESIS"
    s = "".join(c for c in s if c == "°" or unicodedata.category(c) not in ("So", "Cs", "Co", "Cn", "Cc")
                or c in "\t\n\r")
    s = re.sub(r"\s+", " ", s).strip()
    if s.upper() in ERREURS_EXCEL:
        return ""
    return s


def valeur_cellule(v):
    """Valeur brute Excel -> texte propre (dates en AAAA-MM-JJ, 24.0 -> 24)."""
    if v is None:
        return None
    if isinstance(v, (datetime.datetime, datetime.date)):
        return v.strftime("%Y-%m-%d")
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, float):
        if math.isnan(v):
            return None
        return str(int(v)) if v.is_integer() else str(v)
    if isinstance(v, int):
        return str(v)
    return reparer_texte(str(v))


def norm(v):
    s = sans_accents(txt(v).upper().replace("’", "'"))
    return re.sub(r"[^A-Z0-9]+", " ", s).strip()


def code_insee(v):
    s = re.sub(r"[^0-9A-Z]", "", re.sub(r"\.0$", "", txt(v).upper()))
    return s.zfill(5) if s.isdigit() and len(s) < 5 else s


def insee_valide(v):
    return bool(re.fullmatch(r"(\d{2}|2A|2B)\d{3}", v or ""))


def cle_numero(v):
    s = norm(v).replace(" ", "")
    m = re.match(r"^(\d+)(BIS|TER|QUATER|[A-Z])?$", s)
    if not m:
        return s
    suffixe = m.group(2) or ""
    aliases = {"B": "BIS", "T": "TER", "Q": "QUATER"}
    return str(int(m.group(1))) + aliases.get(suffixe, suffixe)


def numero_base(v):
    m = re.match(r"\d+", cle_numero(v))
    return str(int(m.group(0))) if m else ""


TYPES_VOIE = {
    "RUE", "AVENUE", "BOULEVARD", "PLACE", "CHEMIN", "IMPASSE", "ROUTE",
    "ALLEE", "ALLEES", "CITE", "QUAI", "PASSAGE", "SQUARE", "RESIDENCE",
    "SENTIER", "SENTE", "CHAUSSEE", "COURS", "FAUBOURG", "PARVIS", "PROMENADE",
    "RUELLE", "VOIE", "CLOS", "HAMEAU", "LOTISSEMENT", "DOMAINE", "PARC",
    "VILLA", "COUR", "CARREFOUR", "ROND", "RD", "RN", "ESPLANADE", "MAIL",
    "DREVE", "QUARTIER", "COTE", "MONTEE", "TRAVERSE", "VENELLE", "CONTOUR",
    "ESPACE", "PLAINE", "PORT", "PONT", "ZAC", "ZI", "ZA", "HLM", "CORON",
    "FERME", "LIEU", "COURÉE", "COUREE", "BOIS", "CHAMP", "CHAMPS", "PETITE",
    "GRANDE", "GRAND", "PLACETTE", "ROTONDE", "TERRASSE", "TOUR", "FORT",
}
MOTS_VIDES = {
    "RUE", "AVENUE", "AV", "BOULEVARD", "BD", "PLACE", "PL",
    "CHEMIN", "IMPASSE", "ROUTE", "ALLEE", "CITE", "QUAI",
    "PASSAGE", "SQUARE", "RESIDENCE",
}

ABREVIATIONS = [
    (r"\bAV(E|N)?\b\.?", "AVENUE"), (r"\bB(L)?(V)?D\b\.?", "BOULEVARD"),
    (r"^R\b\.?", "RUE"), (r"\bPL\b\.?", "PLACE"), (r"\bCHE(M)?\b\.?", "CHEMIN"),
    (r"\bIMP\b\.?", "IMPASSE"), (r"\bALL\b\.?", "ALLEE"), (r"\bRTE\b\.?", "ROUTE"),
    (r"\bSQ\b\.?", "SQUARE"), (r"\bRES(ID)?\b\.?", "RESIDENCE"),
    (r"\bF(AU)?B(O)?G\b\.?", "FAUBOURG"), (r"\bPASS\b\.?", "PASSAGE"),
    (r"\bCRS\b\.?", "COURS"), (r"\bLOTISST?\b\.?", "LOTISSEMENT"),
    (r"\bST\b\.?", "SAINT"), (r"\bSTE\b\.?", "SAINTE"),
    (r"\bGAL\b\.?|\bGEN\b\.?|\bGL\b\.?", "GENERAL"), (r"\bMAL\b\.?|\bMCHL\b\.?", "MARECHAL"),
    (r"\bPDT\b\.?|\bPRESID\b\.?", "PRESIDENT"), (r"\bDR\b\.?|\bDOCT\b\.?", "DOCTEUR"),
    (r"\bPROF\b\.?", "PROFESSEUR"), (r"\bCDT\b\.?|\bCMDT\b\.?", "COMMANDANT"),
    (r"\bCAPT\b\.?|\bCAPN\b\.?|\bCNE\b\.?", "CAPITAINE"), (r"\bLT\b\.?", "LIEUTENANT"),
    (r"\bCHAUS\b\.?|\bCHSS\b\.?", "CHAUSSEE"), (r"\bN\s*D\b", "NOTRE DAME"),
    (r"\bMGR\b\.?", "MONSEIGNEUR"), (r"\bABB?E\b\.?", "ABBE"),
]


def developper(voie):
    s = voie
    for motif, rempl in ABREVIATIONS:
        s = re.sub(motif, rempl, s)
    return re.sub(r"\s+", " ", s).strip()


NOMBRES = {"UN": "1", "PREMIER": "1", "1ER": "1", "DEUX": "2", "TROIS": "3", "QUATRE": "4",
           "CINQ": "5", "SIX": "6", "SEPT": "7", "HUIT": "8", "NEUF": "9", "DIX": "10",
           "ONZE": "11", "DOUZE": "12", "QUATORZE": "14", "DIX HUIT": "18", "VINGT": "20"}
TITRES = {"JEAN", "GENERAL", "PRESIDENT", "DOCTEUR", "MARECHAL", "ABBE", "SAINT", "SAINTE",
          "COMMANDANT", "CAPITAINE", "LIEUTENANT", "COLONEL", "PROFESSEUR", "MONSEIGNEUR",
          "PROLONGEE", "PROLONGE", "NOUVELLE", "VIEILLE", "GRANDE", "PETITE", "ANCIENNE"}


_UNITES = {"UN": 1, "UNE": 1, "DEUX": 2, "TROIS": 3, "QUATRE": 4, "CINQ": 5, "SIX": 6, "SEPT": 7,
           "HUIT": 8, "NEUF": 9, "DIX": 10, "ONZE": 11, "DOUZE": 12, "TREIZE": 13, "QUATORZE": 14,
           "QUINZE": 15, "SEIZE": 16, "VINGT": 20, "VINGTS": 20, "TRENTE": 30, "QUARANTE": 40,
           "CINQUANTE": 50, "SOIXANTE": 60}


def lettres_en_chiffres(s):
    """'CORON DES CENT VINGT' -> 'CORON DES 120', 'HUIT MAI' -> '8 MAI'."""
    sortie, total, courant, dans = [], 0, 0, False
    mots = s.split()

    def vider():
        nonlocal total, courant, dans
        if dans:
            sortie.append(str(total + courant))
        total, courant, dans = 0, 0, False
    for k, m in enumerate(mots):
        if m in _UNITES:
            courant += _UNITES[m]
            dans = True
        elif m in ("CENT", "CENTS"):
            courant = (courant or 1) * 100
            dans = True
        elif m == "MILLE":
            total += (courant or 1) * 1000
            courant, dans = 0, True
        elif m == "ET" and dans and k + 1 < len(mots) and mots[k + 1] in _UNITES:
            continue
        else:
            vider()
            sortie.append(m)
    vider()
    return " ".join(sortie)


def voie_normalisee(v):
    s = developper(norm(v))
    s = lettres_en_chiffres(s)
    mots = [NOMBRES.get(m, m) for m in s.split() if m not in MOTS_VIDES]
    return " ".join(mots) or s


TYPES_STRICTS = {"RUE", "AVENUE", "BOULEVARD", "PLACE", "CHEMIN", "IMPASSE", "ROUTE", "ALLEE", "QUAI",
                 "PASSAGE", "SQUARE", "SENTIER", "CHAUSSEE", "COURS", "FAUBOURG", "PROMENADE", "RUELLE",
                 "ESPLANADE", "PARVIS", "SENTE", "MAIL", "RIVAGE"}


def nom_sans_type(v):
    """'PLACE DE LA VICTOIRE' et 'Rue de la Victoire' -> 'VICTOIRE'."""
    v = re.sub(r"\(.*?\)", " ", txt(v))
    mots = developper(norm(v)).split()
    while mots and (mots[0] in TYPES_STRICTS or mots[0] in ("ALLEES", "RURAL", "COMMUNAL")):
        mots = mots[1:]
    vides = {"DE", "LA", "LE", "LES", "DU", "DES", "D", "L", "AU", "AUX"}
    return " ".join(m for m in mots if m not in vides)


def type_strict(v):
    m = premier_mot(developper(norm(v))).replace("ALLEES", "ALLEE").replace("SENTE", "SENTIER")
    return m if m in TYPES_STRICTS else ""


TYPES_LIEUX = {"CITE", "RESIDENCE", "HAMEAU", "CLOS", "DOMAINE", "LOTISSEMENT", "LIEU", "LIEUDIT",
               "QUARTIER", "CORON", "COUR", "COUREE", "VILLA", "FERME", "PARC"}


def similarite(a, b):
    r = _similarite(a, b)
    # "BOULEVARD DE METZ" et "RUE DU METZ" ne sont pas la meme voie ;
    # "CITE THIVRIER" n'est pas forcement "RUE ISIDORE THIVRIER".
    b2 = re.sub(r"\(.*?\)", " ", txt(b))
    ta, tb = type_strict(a), type_strict(b2)
    la = premier_mot(developper(norm(a))) in TYPES_LIEUX
    lb = premier_mot(developper(norm(b2))) in TYPES_LIEUX
    if (ta and tb and ta != tb) or (ta and lb) or (la and tb):
        r = min(r, 0.75)
    return r


def _similarite(a, b):
    # "Rue Kuhlmann (Lomme)" : la commune deleguee entre parentheses est ignoree.
    b = re.sub(r"\(.*?\)", " ", txt(b))
    na, nb = voie_normalisee(a), voie_normalisee(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    r = difflib.SequenceMatcher(None, na, nb).ratio()
    # Mots ignores (DE, LA, DU...) : comparaison sur les mots significatifs.
    vides = {"DE", "LA", "LE", "LES", "DU", "DES", "D", "L", "ET", "A", "AU", "AUX"}
    ma = " ".join(m for m in na.split() if m not in vides)
    mb = " ".join(m for m in nb.split() if m not in vides)
    if ma and mb:
        # Initiales : "P ET M CURIE" vs "PIERRE ET MARIE CURIE".
        mots_b = mb.split()
        if any(len(m) == 1 for m in ma.split()):
            ma = " ".join(next((w for w in mots_b if w[0] == m and len(w) > 1), m) if len(m) == 1 else m
                          for m in ma.split())
        # Le score repose sur les mots significatifs ("DE LA" ne compte pas).
        r = difflib.SequenceMatcher(None, ma, mb).ratio()
        # Espaces : "LABRUYERE" vs "LA BRUYERE" (seulement si quasi identique).
        r2 = difflib.SequenceMatcher(None, ma.replace(" ", ""), mb.replace(" ", "")).ratio()
        if r2 >= 0.92:
            r = max(r, r2)
        # Prenom / titre / annee omis : "RUE JAURES" vs "RUE JEAN JAURES",
        # "RUE DU 8 MAI" vs "RUE DU HUIT MAI 1945".
        sa, sb = set(ma.split()), set(mb.split())
        if sa and sb and sa != sb and (sa <= sb or sb <= sa):
            petit, grand = (sa, sb) if len(sa) < len(sb) else (sb, sa)
            extra = grand - petit
            # "RUE DU MOULIN" n'est pas "RUE JEAN MOULIN" (article = nom commun).
            court, long_ = (na, nb) if len(sa) < len(sb) else (nb, na)
            mots_c, mots_l = court.split(), long_.split()
            premier_sig = next((k for k, m in enumerate(mots_c) if m in petit), 0)
            k_l = next((k for k, m in enumerate(mots_l) if m in petit), 0)
            avant_c = mots_c[premier_sig - 1] if premier_sig > 0 else ""
            avant_l = mots_l[k_l - 1] if k_l > 0 else ""
            article = avant_c in ("DU", "DES", "LA", "LE", "LES", "AU", "AUX") and avant_l != avant_c
            if article and not all(re.fullmatch(r"\d{4}", m) for m in extra) and extra.isdisjoint({"GENERAL", "MARECHAL", "DOCTEUR", "PRESIDENT", "COMMANDANT",
                                             "CAPITAINE", "LIEUTENANT", "COLONEL", "PROFESSEUR"}):
                pass
            elif sum(len(m) for m in petit) >= 4 and (
                    (len(petit) >= 2 and len(extra) <= 2) or all(m in TITRES or re.fullmatch(r"\d{4}", m) for m in extra)):
                r = max(r, 0.85)
            elif len(petit) == 1 and len(next(iter(petit))) >= 5 and len(extra) <= 2 and (
                    (ma if len(sa) > len(sb) else mb).split()[-1] == next(iter(petit)) or
                    (ma if len(sa) > len(sb) else mb).split()[0] == next(iter(petit))):
                # Prenom omis : "RUE RAVEL" vs "RUE MAURICE RAVEL".
                r = max(r, 0.80)
    return round(r, 3)

# =============================================================================
# CONVERSION WGS84 -> LAMBERT 93 (EPSG:2154), formule IGN ALG0003
# =============================================================================

_N = 0.7256077650532670
_C = 11754255.4260960
_XS = 700000.0
_YS = 12655612.0498760
_E = 0.08181919104281579
_LON0 = math.radians(3.0)


def vers_lambert93(lon, lat):
    if lon is None or lat is None:
        return None, None
    phi = math.radians(lat)
    sp = math.sin(phi)
    lat_iso = 0.5 * math.log((1 + sp) / (1 - sp)) - _E / 2 * math.log((1 + _E * sp) / (1 - _E * sp))
    r = _C * math.exp(-_N * lat_iso)
    g = _N * (math.radians(lon) - _LON0)
    return round(_XS + r * math.sin(g), 2), round(_YS - r * math.cos(g), 2)

# =============================================================================
# LECTURE DU FICHIER ET DETECTION AUTOMATIQUE DES COLONNES
# =============================================================================
# Les fichiers recus n'ont jamais la meme structure. Chaque colonne est donc
# reconnue d'abord par son CONTENU (echantillon de valeurs), puis par son nom :
#   - adresse complete "12 RUE X 59000 LILLE" dans une seule colonne ;
#   - adresse sur plusieurs lignes (ligne 1 a 4, complements) ;
#   - numero et voie dans deux colonnes separees ;
#   - code postal, code INSEE, commune presents ou absents.

RE_CP_COMMUNE_FIN = re.compile(r"[\s,;\-]+(\d{5})[\s,\-]+([A-Za-zÀ-ÿœŒ' \-]+?)\s*(?:CEDEX\s*\d*)?$", re.I)
# Ordre inverse : "DUNKERQUE 59140 RUE CAUMARTIN 12".
RE_CP_COMMUNE_DEBUT = re.compile(r"^([A-Za-zÀ-ÿœŒ' \-]{3,}?)[\s,\-]+(\d{5})[\s,\-]+(.*[A-Za-z].*)$")
# Adresse inexploitable : renvoi a une autre ligne, inconnue, sans domicile...
ADRESSES_REFUS = {"IDEM", "ID", "DITO", "DITTO", "INCONNUE", "INCONNU", "SDF", "SANS DOMICILE FIXE",
                  "NEANT", "NON RENSEIGNE", "NON RENSEIGNEE", "NR", "NC", "A COMPLETER", "XXX", "X"}


def nettoyer_numero(v):
    """Numero de voie saisi dans une colonne a part -> (numero, anomalie)."""
    s = txt(v).replace("'", "").replace("\u00a0", " ").strip().upper()
    s = re.sub(r"^(?:N°|N\s*O\.?|NUM(?:ERO)?\.?|N\.?)\s*(?=\d)", "", s)
    if not s:
        return "", ""
    if re.match(r"^\d{4}-\d{2}-\d{2}", s):
        return "", f"numero illisible (transforme en date par Excel : {s[:10]})"
    if re.fullmatch(r"S\s*/\s*N|SN|SANS( N(UMERO|°)?)?", s):
        return "", "sans numero (S/N)"
    if s.startswith("-"):
        return "", f"numero negatif ({s}) ignore"
    m = re.match(r"^(\d{1,6})(?:[.,]0+)?\s*(BIS|TER|QUATER|[A-Z](?![A-Z]))?\s*(.*)$", s)
    if not m:
        return "", f"numero non reconnu ({s})"
    n, suf, reste = int(m.group(1)), m.group(2) or "", m.group(3)
    if n == 0:
        return "", "numero 0"
    if n > 9999:
        return "", f"numero improbable ({n}) ignore"
    note = f"plusieurs numeros ({s}) : {n} retenu" if re.search(r"\d", reste) else ""
    return f"{n} {suf}".strip(), note


def nettoyer_cp(v):
    s = txt(v).upper().replace("\u00a0", " ")
    s = re.sub(r"^(F|FR|FRANCE)\s*-?\s*(?=\d)", "", s)
    s = re.sub(r"(?<=\d)[\s.](?=\d{3}\b)", "", s)        # "59 180" -> "59180"
    s = re.sub(r"\.0+$", "", s)
    s = re.sub(r"\s*CEDEX.*$", "", s).strip()
    return s


def nettoyer_commune(v):
    """'Lille Cedex', 'SAINT POL/MER', 'St Amand les Eaux', 'AULNOYE\\nAYMERIES'..."""
    s = txt(v)
    if not s or s.upper() in ERREURS_EXCEL:
        return ""
    s = re.sub(r"(?i)\bcedex\b\s*\d*", " ", s)
    s = re.sub(r"(?i)/\s*MER\b", " SUR MER", s)
    s = re.sub(r"(?i)\bSTE\b\.?", "SAINTE", s)
    s = re.sub(r"(?i)\bST\b\.?", "SAINT", s)
    s = re.sub(r"\s+\d+\s*$", "", s)                     # "Dunkerque 1"
    s = re.sub(r"\s+", " ", s).strip(" -,")
    return "" if norm(s) in ADRESSES_REFUS else s
NOMS_EXCLUS = ("DATE", "NAISS", "TEL", "MAIL", "MONTANT", "NOM", "PRENOM", "CIVILITE", "SEXE",
               "IDENT", "ID ", "NUM ALLOC", "MATRICULE", "AGE", "STATUT", "ETAT", "TYPE", "ROLE",
               "SIRET", "SIREN", "UAI", "RNE", "QPV", "IRIS", "LATITUDE", "LONGITUDE", "X ", "Y ")


def lire_tableau(fichier, feuille=None):
    """Retourne {nom_feuille: DataFrame brut sans en-tete}."""
    ext = fichier.suffix.lower()
    if ext in (".csv", ".txt"):
        brut = fichier.read_bytes()
        for enc in ("utf-8-sig", "cp1252", "latin-1"):
            try:
                texte = brut.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        try:
            sep = csv.Sniffer().sniff(texte[:20000], delimiters=",;\t|").delimiter
        except csv.Error:
            sep = ";" if texte[:20000].count(";") > texte[:20000].count(",") else ","
        df = pd.read_csv(io.StringIO(texte), sep=sep, header=None, dtype=str)
        return {fichier.stem[:25]: df.apply(lambda c: c.map(valeur_cellule))}
    if ext in (".xlsx", ".xlsm"):
        return lire_xlsx(fichier, feuille)
    try:
        classeur = pd.ExcelFile(fichier)
    except ImportError as exc:
        raise ImportError(f"{exc}\nPour lire un .xls, installez xlrd (pip install xlrd) "
                          f"ou enregistrez le fichier en .xlsx.")
    feuilles = [feuille] if feuille else classeur.sheet_names
    return {f: classeur.parse(f, header=None, dtype=str).apply(lambda c: c.map(valeur_cellule))
            for f in feuilles}


def lire_xlsx(fichier, feuille=None):
    """Lecture fine d'un .xlsx : valeurs calculees des formules, cellules
    fusionnees verticalement recopiees, onglets et colonnes masques ignores
    (les lignes masquees sont gardees)."""
    import openpyxl
    wb = openpyxl.load_workbook(fichier, data_only=True)
    sortie = {}
    for ws in wb.worksheets:
        if feuille and ws.title != feuille:
            continue
        if ws.sheet_state != "visible" and not feuille:
            journal(f"  onglet {ws.title!r} masque : ignore")
            continue
        lignes = [list(r) for r in ws.iter_rows(values_only=True)]
        if not lignes:
            sortie[ws.title] = pd.DataFrame()
            continue
        larg = max(len(r) for r in lignes)
        lignes = [r + [None] * (larg - len(r)) for r in lignes]
        # Cellule fusionnee sur plusieurs lignes ("Douai" sur 3 lignes) :
        # la valeur est recopiee. Les fusions horizontales (titres) non.
        for plage in ws.merged_cells.ranges:
            if plage.max_row > plage.min_row:
                v = lignes[plage.min_row - 1][plage.min_col - 1]
                for i in range(plage.min_row - 1, min(plage.max_row, len(lignes))):
                    for j in range(plage.min_col - 1, min(plage.max_col, larg)):
                        lignes[i][j] = v
        masquees = set()
        for dim in ws.column_dimensions.values():
            if dim.hidden and dim.min:
                masquees.update(range(dim.min - 1, (dim.max or dim.min)))
        df = pd.DataFrame(lignes).apply(lambda c: c.map(valeur_cellule))
        if masquees:
            noms = [txt(df.iloc[:30, j].dropna().iloc[0]) if df.iloc[:30, j].notna().any() else j
                    for j in sorted(masquees) if j < larg]
            journal(f"  onglet {ws.title!r} : colonne(s) masquee(s) ignoree(s) : {noms}")
            df = df.drop(columns=[j for j in masquees if j < larg])
            df.columns = range(df.shape[1])
        sortie[ws.title] = df
    return sortie


def trouver_entete(brut):
    """En-tete = ligne (parmi les 30 premieres) qui a le plus de cellules
    texte non vides, suivie de lignes de donnees."""
    meilleur_i, meilleur_n = 0, -1
    for i in range(min(30, len(brut))):
        vals = [txt(x) for x in brut.iloc[i].tolist()]
        n = sum(1 for v in vals if v and not re.fullmatch(r"[\d\s.,/:-]+", v))
        if n > meilleur_n + 1 or (n > meilleur_n and i == 0):
            meilleur_i, meilleur_n = i, n
    return meilleur_i


def tableau_avec_entete(brut):
    i = trouver_entete(brut)
    entetes, vus = [], Counter()
    for j, c in enumerate(brut.iloc[i].tolist()):
        nom = re.sub(r"\s+", " ", txt(c)).strip() or f"Colonne {j + 1}"
        vus[nom] += 1
        entetes.append(nom if vus[nom] == 1 else f"{nom} ({vus[nom]})")
    df = brut.iloc[i + 1:].copy()
    df.columns = entetes
    df = df.fillna("")
    df = df[df.apply(lambda r: any(txt(x) for x in r), axis=1)]
    # En-tete repete au milieu des donnees (copier-coller de deux extractions).
    ent = [norm(e) for e in entetes]
    repete = df.apply(lambda r: sum(norm(x) == e and e != "" for x, e in zip(r, ent)) >= max(2, len(ent) // 2), axis=1)
    # Lignes de total ("TOTAL", "total", "Sous-total"...).
    total = df.apply(lambda r: any(re.fullmatch(r"(SOUS )?TOTAL( GENERAL)?|TOTAUX", norm(x)) for x in r), axis=1)
    nb_ignorees = int(repete.sum() + (total & ~repete).sum())
    df = df[~repete & ~total]
    # Notes de bas de tableau : lignes a une seule cellule apres la derniere
    # vraie ligne de donnees.
    if df.shape[1] >= 3 and len(df):
        remplies = df.apply(lambda r: sum(bool(txt(x)) for x in r), axis=1)
        multi = remplies[remplies >= 2]
        if len(multi):
            fin = df.index.get_loc(multi.index[-1])
            nb_ignorees += len(df) - fin - 1
            df = df.iloc[:fin + 1]
    if nb_ignorees:
        journal(f"  {nb_ignorees} ligne(s) ignoree(s) : en-tete repete, total ou note de bas de tableau")
    vides = [c for c in df.columns if not df[c].astype(str).str.strip().any()]
    return i, df.drop(columns=vides)


def profil_colonne(nom, serie):
    """Mesure ce que contient une colonne (proportions sur un echantillon)."""
    vals = [nettoyer_ligne(v) for v in serie.tolist() if txt(v)]
    remplissage = len(vals) / max(len(serie), 1)
    if len(vals) > 400:
        pas = len(vals) / 400
        vals = [vals[int(k * pas)] for k in range(400)]
    n = max(len(vals), 1)
    nn = norm(nom)
    p = {"nom": nom, "nn": nn, "remplissage": remplissage}
    p["cinq_chiffres"] = sum(bool(re.fullmatch(r"(\d{5}|2[AB]\d{3})", v.replace(" ", ""))) for v in vals) / n
    p["numero"] = sum(bool(re.fullmatch(r"\d{1,5}\s*(BIS|TER|QUATER|[A-Z])?", v)) for v in vals) / n
    p["voie_seule"] = sum(bool(v) and not re.match(r"\d", v) and est_type_voie(premier_mot(developper(v)))
                          for v in vals) / n
    ana = [analyser_ligne(v) for v in vals]
    # Une vraie adresse contient un type de voie (RUE, AVENUE...) quelque part.
    p["adresse"] = sum(a[0] == "voie_num" and any(est_type_voie(m) for m in a[2].split()) for a in ana) / n
    p["avec_cp"] = sum(bool(RE_CP_COMMUNE_FIN.search(v)) for v in vals) / n
    p["complement"] = sum(a[0] in ("complement", "lieu") for a in ana) / n
    p["texte_sans_chiffre"] = sum(bool(re.fullmatch(r"[A-Z' \-]{2,60}", v)) for v in vals) / n
    p["distincts"] = len(set(vals)) / n
    p["exclu"] = any(x in f" {nn} " for x in NOMS_EXCLUS) and not any(
        k in nn for k in ("ADRESSE", "ADR", "VOIE", "RUE", "COMMUNE", "VILLE", "POSTAL", "INSEE"))
    return p


_CACHE_COMMUNES = {}


def taux_communes(serie, n=12):
    """Part des valeurs d'une colonne reconnues comme noms de commune."""
    vals = [v for v in pd.unique(serie.astype(str).str.strip()) if v][:n]
    if not vals:
        return 0
    def connue(v):
        r = geocoder_json(v, None, "municipality", 1)
        return v, bool(r.get("city")) and difflib.SequenceMatcher(None, norm(v), norm(r.get("city"))).ratio() >= 0.8

    a_faire = [v for v in vals if v not in _CACHE_COMMUNES]
    if a_faire:
        with ThreadPoolExecutor(min(NB_THREADS, len(a_faire))) as ex:
            _CACHE_COMMUNES.update(ex.map(connue, a_faire))
    return sum(_CACHE_COMMUNES[v] for v in vals) / len(vals)


def detecter_colonnes(df):
    """Retourne (lignes_adresse, col_numero, col_voie, col_cp, col_insee, col_commune,
    col_adresse_complete, explications)."""
    profils = [profil_colonne(c, df[c]) for c in df.columns]
    pris, notes = set(), []

    def choisir(cands, role):
        cands = [c for c in cands if c[1]["nom"] not in pris and c[0] > 0]
        if not cands:
            return None
        cands.sort(key=lambda c: -c[0])
        nom = cands[0][1]["nom"]
        pris.add(nom)
        notes.append(f"{role} = {nom!r}")
        return nom

    actifs = [p for p in profils if not p["exclu"] and p["remplissage"] > 0.02]
    # Code INSEE / code postal : 5 chiffres ; le nom de colonne departage.
    # Un vrai code postal / INSEE se repete (beaucoup de lignes par commune) ;
    # un identifiant ou un numero de ligne, non.
    cinq = [p for p in actifs if p["cinq_chiffres"] > 0.8 and p["distincts"] < 0.6]
    col_insee = choisir([(p["cinq_chiffres"] + 2 * any(k in p["nn"] for k in ("INSEE", "CODE COMMUNE", "COG", "CODE COM", "CITYCODE"))
                          - 3 * any(k in p["nn"] for k in ("POSTAL", "CP")), p) for p in cinq
                         if any(k in p["nn"] for k in ("INSEE", "COMMUNE", "COG", "CODE COM", "CITYCODE"))
                         and not any(k in p["nn"].split() for k in ("CP", "POSTAL"))], "code INSEE")
    col_cp = choisir([(p["cinq_chiffres"] + 2 * any(k in p["nn"].split() or k in p["nn"] for k in ("POSTAL", "CP", "ZIP")), p)
                      for p in cinq], "code postal")
    # Voie sans numero + numero seul dans une autre colonne (a coller).
    col_numero = col_voie = None
    # Groupe "Adresse ligne 1..4" : ce sont les lignes d'adresse, meme si
    # l'une d'elles ne contient que des voies sans numero.
    groupe = [p for p in actifs if re.search(r"\b(LIGNE|L)\s*\d\b", p["nn"]) and
              any(k in p["nn"] for k in ("ADRESSE", "ADR", "ADRE"))]
    voies = [p for p in actifs if p["voie_seule"] > 0.4] if len(groupe) < 2 else []
    if voies:
        col_voie = choisir([(p["voie_seule"] + ("VOIE" in p["nn"] or "RUE" in p["nn"]), p) for p in voies], "voie")
        ordre = list(df.columns)
        iv = ordre.index(col_voie)
        nom_num = lambda p: any(k in p["nn"].split() for k in ("N", "NO", "NUM", "NUMERO")) and len(p["nn"].split()) <= 3
        nums = [p for p in actifs if p["numero"] > 0.5 and (p["distincts"] < 0.9 or nom_num(p)) and p["nom"] not in pris]
        # Le numero est en general juste avant la voie ; le nom aide aussi.
        col_numero = choisir([(p["numero"] + any(k in p["nn"].split() for k in ("N", "NO", "NUM", "NUMERO"))
                               + 1 / (1 + abs(ordre.index(p["nom"]) - iv)), p) for p in nums
                              if nom_num(p) or "NUM" in p["nn"] or abs(ordre.index(p["nom"]) - iv) <= 2], "numero")
    # Colonnes "adresse" (numero + voie dans la meme cellule).
    adresses = [p for p in actifs if p["nom"] not in pris and p["adresse"] > 0.25]
    completes = [p for p in adresses if p["avec_cp"] > 0.5]
    simples = [p for p in adresses if p["avec_cp"] <= 0.5]
    col_complete = None
    lignes = []
    col_secours = None
    if col_voie:
        lignes = []  # le numero (s'il existe) et la voie seront colles
        if completes:
            # Adresse complete en texte libre en plus des colonnes eclatees :
            # utilisee en secours (colonnes vides) et pour detecter les conflits.
            completes.sort(key=lambda p: -p["adresse"])
            col_secours = completes[0]["nom"]
            pris.add(col_secours)
            notes.append(f"adresse complete de secours = {col_secours!r}")
    elif len(groupe) >= 2:
        noms = [p["nom"] for p in groupe]
        pris.update(noms)
        lignes = noms
        notes.append(f"adresse (lignes) = {noms}")
    elif simples:
        # Adresse sur plusieurs colonnes (ligne 1..4) : on garde toutes celles
        # qui contiennent des numeros+voies ou des complements, dans l'ordre.
        noms = [p["nom"] for p in simples]
        pris.update(noms)
        lignes = noms
        notes.append(f"adresse = {noms}")
    elif completes:
        completes.sort(key=lambda p: -p["adresse"])
        col_complete = completes[0]["nom"]
        pris.add(col_complete)
        notes.append(f"adresse complete (avec CP et commune) = {col_complete!r}")
    # Complements (appartement, batiment, residence, lieu-dit...).
    compl = [p["nom"] for p in actifs if p["nom"] not in pris and (
        p["complement"] > 0.3 or any(k in p["nn"] for k in (
            "COMPLEMENT", "APPART", "ETAGE", "ESCALIER", "BATIMENT", "RESIDENCE", "LIEU DIT", "LIEUDIT",
            "ADRESSE LIGNE", "ADRESSE 2", "ADRESSE 3", "ADR2", "ADR3")))
        and p["avec_cp"] < 0.5 and p["texte_sans_chiffre"] < 0.95 or (
        p["nom"] not in pris and "ADRESSE LIGNE" in p["nn"])]
    if compl:
        pris.update(compl)
        notes.append(f"complements = {compl}")
        # On respecte l'ordre des colonnes du fichier.
        ordre = list(df.columns)
        lignes = sorted(set(lignes) | set(compl), key=ordre.index)
    # "Adresse ligne 4", "Adresse ligne 1"... dans le desordre : on remet 1 -> 4.
    nums_l = [re.search(r"\b(?:LIGNE|L|ADR|ADRESSE|ADRE)\s*(\d)\b", p) for p in (norm(c) for c in lignes)]
    if len(lignes) > 1 and all(nums_l):
        lignes = [c for _, c in sorted(zip([int(m.group(1)) for m in nums_l], lignes))]
        notes.append(f"lignes d'adresse remises dans l'ordre : {lignes}")
    # Commune : texte sans chiffre, dont les valeurs sont de vraies communes
    # (verifie sur un echantillon via l'API), nom explicite de preference.
    cands = []
    for p in actifs:
        if p["nom"] in pris or p["texte_sans_chiffre"] < 0.6 or p["distincts"] > 0.9:
            continue
        bonus = 2 * any(k in p["nn"] for k in ("COMMUNE", "VILLE", "LOCALITE", "CITY", "LIBELLE COM"))
        malus = 2 * any(k in p["nn"] for k in ("CODE", "INSEE", "DTAS", "CANTON", "TERRITOIRE",
                                                "ARRONDISSEMENT", "EPCI", "QPV", "STRUCTURE"))
        cands.append((p["texte_sans_chiffre"] + bonus - malus, p))
    cands.sort(key=lambda c: -c[0])
    col_commune = None
    for sc, p in cands[:4]:
        if taux_communes(df[p["nom"]]) >= 0.6:
            col_commune = choisir([(sc, p)], "commune")
            break
    if not (lignes or col_complete or col_voie):
        raise KeyError("Aucune colonne d'adresse reconnue. Colonnes du fichier : "
                       f"{list(df.columns)}. Renseignez COLONNES_ADRESSE en haut du script.")
    return lignes, col_numero, col_voie, col_cp, col_insee, col_commune, col_complete, notes, col_secours


def couper_adresse_complete(v):
    """'APPT 3 12 RUE X 59000 LILLE' ou 'LILLE 59000 RUE X 12' -> (adresse, CP, commune)."""
    v = re.sub(r"\s+", " ", txt(v)).strip(" ,;-")
    m = RE_CP_COMMUNE_FIN.search(v)
    if m and re.search(r"[A-Za-z]{2,}", v[:m.start()]):
        return v[:m.start()].strip(" ,;-"), m.group(1), m.group(2).strip(" -")
    m = RE_CP_COMMUNE_DEBUT.match(v)
    if m and not re.search(r"\d", m.group(1)):
        return m.group(3).strip(" ,;-"), m.group(2), m.group(1).strip(" -")
    return v, "", ""


def preparer(df):
    """Construit les colonnes de travail _L1.._Ln, _CP, _INSEE, _COMMUNE,
    _NOTES (anomalies de saisie) et _ALERTES (incoherences a verifier)."""
    lignes, c_num, c_voie, c_cp, c_insee, c_com, c_complete, notes, c_secours = detecter_colonnes(df)
    # Reglages manuels facultatifs (en haut du script).
    if COLONNES_ADRESSE:
        lignes, c_num, c_voie, c_complete, c_secours = list(COLONNES_ADRESSE), None, None, None, None
    c_cp = COLONNE_CODE_POSTAL or c_cp
    c_insee = COLONNE_CODE_INSEE or c_insee
    c_com = COLONNE_COMMUNE or c_com
    for c in (lignes or []) + [c_num, c_voie, c_cp, c_insee, c_com, c_complete, c_secours]:
        if c and c not in df.columns:
            raise KeyError(f"Colonne {c!r} introuvable. Colonnes du fichier : {list(df.columns)}")
    for n in notes:
        journal(f"  colonne detectee : {n}")

    w = pd.DataFrame(index=df.index)
    notes_l = {i: [] for i in df.index}
    alertes = {i: [] for i in df.index}
    cols = []
    for k, c in enumerate(lignes, 1):
        w[f"_L{k}"] = df[c].map(txt)
        cols.append(f"_L{k}")
    if c_voie:
        valeurs = []
        for i in df.index:
            voie = txt(df.at[i, c_voie])
            num, note = nettoyer_numero(df.at[i, c_num]) if c_num else ("", "")
            if note:
                notes_l[i].append(note)
            mv = re.match(r"^\s*(\d{1,4})\b", voie)
            if mv and re.search(r"[A-Za-z]{3,}", voie) and not re.match(r"^\s*\d+\s*(ER|E|EME)?\s+(" +
                                                                       "|".join(("JANVIER", "FEVRIER", "MARS", "AVRIL", "MAI", "JUIN", "JUILLET", "AOUT", "SEPTEMBRE", "OCTOBRE", "NOVEMBRE", "DECEMBRE")) + r")\b", norm(voie)):
                # Numero deja dans le libelle : "18 RUE DU BARREAU" (+ colonne N° = 18).
                if num and numero_base(num) != str(int(mv.group(1))):
                    notes_l[i].append(f"numero {num} de la colonne different de celui du libelle "
                                      f"({mv.group(1)}) : numero du libelle retenu")
                valeurs.append(voie)
            else:
                valeurs.append(f"{num} {voie}".strip() if voie else "")
        w["_LNV"] = valeurs
        cols.append("_LNV")
    cp = df[c_cp].map(txt) if c_cp else pd.Series("", index=df.index)
    com = df[c_com].map(txt) if c_com else pd.Series("", index=df.index)
    cp, com = cp.copy(), com.copy()
    if c_complete:
        parts = df[c_complete].map(couper_adresse_complete)
        w["_LC"] = parts.map(lambda x: x[0])
        cols.append("_LC")
        cp = cp.where(cp.str.strip() != "", parts.map(lambda x: x[1]))
        com = com.where(com.str.strip() != "", parts.map(lambda x: x[2]))
    secours_l = {}
    if c_secours:
        for i in df.index:
            brut = txt(df.at[i, c_secours])
            if not brut:
                continue
            adr, cp2, com2 = couper_adresse_complete(brut)
            if not w.at[i, "_LNV"]:
                w.at[i, "_LNV"] = adr
                notes_l[i].append(f"colonnes d'adresse vides : adresse lue dans {c_secours!r}")
                if not txt(cp.get(i)):
                    cp.at[i] = cp2
                if not txt(com.get(i)):
                    com.at[i] = com2
                continue
            a1 = analyser_ligne(nettoyer_ligne(adr))
            a2 = analyser_ligne(nettoyer_ligne(w.at[i, "_LNV"]))
            # "SECOND ETAGE 20 RUE DU CHEMIN DE FER" contient "20 RUE DU CHEMIN DE FER" :
            # l'etage / l'appartement n'est pas une adresse contradictoire.
            n_det = " ".join(norm(w.at[i, "_LNV"]).split())
            if n_det and re.search(r"[A-Z]{3,}", n_det) and f" {n_det} " in f" {' '.join(norm(adr).split())} ":
                continue
            if a1[2] and a2[2] and (similarite(a1[2], a2[2]) < SEUIL_SIMILARITE_MIN or (
                    a1[1] and a2[1] and numero_base(a1[1]) != numero_base(a2[1]))):
                alertes[i].append(f"adresse complete ({brut}) differente des colonnes detaillees")
                secours_l[i] = adr
    if secours_l:
        # Adresse complete contradictoire : proposee comme ligne alternative.
        w.insert(0, "_LS", [secours_l.get(i, "") for i in df.index])
        cols.insert(0, "_LS")
    # Ligne par ligne : "12 RUE X 59000 LILLE" dans une colonne d'adresse
    # alors que les colonnes CP / commune sont vides (ou absentes).
    for c in cols:
        for i, v in w[c].items():
            adr, cp2, com2 = couper_adresse_complete(v)
            if cp2 and re.search(r"[A-Za-z]{2,}", adr):
                w.at[i, c] = adr
                if not txt(cp.get(i)):
                    cp.at[i] = cp2
                if not txt(com.get(i)):
                    com.at[i] = com2
    w["_CP"] = cp.map(nettoyer_cp)
    w["_INSEE"] = df[c_insee].map(txt) if c_insee else ""
    w["_COMMUNE"] = com.map(txt)
    w["_NOTES"] = [notes_l[i] for i in df.index]
    w["_ALERTES"] = [alertes[i] for i in df.index]
    origine = [c for c in lignes] + [c for c in (c_num, c_voie) if c] + \
        ([c_complete] if c_complete else [])
    return w, cols, origine


_CACHE_INSEE = {}


def insee_existe(code):
    """(existe, nom) : le code INSEE est-il connu de la BAN ?"""
    if code not in _CACHE_INSEE:
        trouve = ""
        for q in ("rue", "route", "chemin", "place", "allee", "impasse"):
            r = geocoder_json(q, code, "street", 1, autocomplete=1)
            if r.get("city"):
                trouve = r.get("city")
                break
        _CACHE_INSEE[code] = (bool(trouve), trouve)
    return _CACHE_INSEE[code]


_CACHE_CP = {}


def cp_de_la_commune(cp, insee):
    """Le code postal est-il utilise par la commune ? None si le CP n'existe
    pas dans la BAN (CEDEX, boite postale...)."""
    cle = (cp, insee)
    if cle not in _CACHE_CP:
        ok = any(geocoder_json(q, insee, "street", 1, postcode=cp, autocomplete=1).get("type")
                 for q in ("rue", "route", "place", "chemin"))
        if ok:
            _CACHE_CP[cle] = True
        else:
            existe = any(geocoder_json(q, None, "street", 1, postcode=cp, autocomplete=1).get("type")
                         for q in ("rue", "route", "chemin"))
            _CACHE_CP[cle] = False if existe else None
    return _CACHE_CP[cle]


def resoudre_communes(w):
    """Nettoie CP / INSEE / commune ligne par ligne, retrouve le code INSEE a
    partir du nom (+ CP), corrige les anciens codes, et signale les
    incoherences (INSEE d'une commune, nom d'une autre)."""
    cps, insees, coms = [], [], []
    for i in w.index:
        cp, ins_brut, com = nettoyer_cp(w.at[i, "_CP"]), txt(w.at[i, "_INSEE"]), txt(w.at[i, "_COMMUNE"])
        notes = w.at[i, "_NOTES"]
        # Colonnes decalees : un nom de commune dans la colonne INSEE.
        if re.search(r"[A-Za-z]{3}", ins_brut) and not insee_valide(code_insee(ins_brut)):
            if not norm(com) or re.fullmatch(r"\d{5}", nettoyer_cp(com)):
                notes.append(f"colonnes decalees : commune {ins_brut!r} lue dans la colonne INSEE")
                if re.fullmatch(r"\d{5}", nettoyer_cp(com)) and not cp:
                    cp = nettoyer_cp(com)
                    notes.append("code postal lu dans la colonne commune")
                com, ins_brut = ins_brut, ""
        # Code postal dans la colonne commune.
        if re.fullmatch(r"\d{5}", nettoyer_cp(com)):
            if not cp:
                cp = nettoyer_cp(com)
                notes.append("code postal lu dans la colonne commune")
            com = ""
        if re.fullmatch(r"\d{5}", nettoyer_cp(ins_brut)) and not insee_valide(code_insee(ins_brut)):
            ins_brut = ""
        com = nettoyer_commune(com)
        ins = code_insee(ins_brut) if not re.search(r"[A-Za-z]{3}", ins_brut) else ""
        if ins in ALIASES_COMMUNES:
            notes.append(f"ancien code INSEE {ins} remplace par {ALIASES_COMMUNES[ins]}")
            ins = ALIASES_COMMUNES[ins]
        if ins and not insee_valide(ins):
            notes.append(f"code INSEE illisible ({ins_brut})")
            ins = ""
        if re.fullmatch(r"\d{4}", cp) and ins.startswith("0"):
            cp = "0" + cp                                    # zero perdu (Excel)
        cps.append(cp)
        insees.append(ins)
        coms.append(com)
    w["_CP"], w["_INSEE"], w["_COMMUNE"] = cps, insees, coms

    # Existence des codes INSEE (un code postal saisi a la place : 59000).
    codes = sorted({c for c in insees if c})
    if codes:
        journal(f"Verification de {len(codes)} codes INSEE...")
        with ThreadPoolExecutor(NB_THREADS) as ex:
            for n, _ in enumerate(ex.map(insee_existe, codes), 1):
                AVANCEMENT.maj("communes", n, 2 * len(codes))
    # Code INSEE depuis le nom de commune (toutes les lignes qui ont un nom,
    # pour controler la coherence nom / code).
    noms = completer_insee(w)
    for k, i in enumerate(w.index):
        ins, cp, com = w.at[i, "_INSEE"], w.at[i, "_CP"], w.at[i, "_COMMUNE"]
        par_nom = noms.get((txt(cp), norm(com)), "")
        if ins:
            existe, ville = insee_existe(ins)
            if not existe:
                w.at[i, "_NOTES"].append(f"code INSEE {ins} inexistant" + (
                    " (probablement un code postal)" if ins[:2].isdigit() else ""))
                if not cp and re.fullmatch(r"\d{5}", ins):
                    w.at[i, "_CP"] = ins
                w.at[i, "_INSEE"] = par_nom
            elif par_nom and par_nom != ins and not (par_nom, ins[:3]) in (("75056", "751"), ("69123", "693"), ("13055", "132")):
                if re.fullmatch(r"\d{5}", cp) and cp_de_la_commune(cp, par_nom) and not cp_de_la_commune(cp, ins):
                    # Le code postal donne raison au nom de commune.
                    w.at[i, "_INSEE"] = par_nom
                    w.at[i, "_ALERTES"].append(f"code INSEE {ins} ({ville}) incoherent avec la commune {com!r} "
                                               f"et le code postal {cp} : commune {com!r} retenue")
                else:
                    w.at[i, "_ALERTES"].append(f"code INSEE {ins} ({ville}) incoherent avec la commune {com!r}")
        else:
            w.at[i, "_INSEE"] = par_nom
    return w


def completer_insee(w):
    """Retourne {(CP, NOM NORMALISE): code INSEE} pour les noms de commune
    du fichier (commune deleguee, homonymes, noms abreges...)."""
    a_faire = {}
    for cp, ins, com in zip(w["_CP"], w["_INSEE"], w["_COMMUNE"]):
        if not norm(com):
            continue
        a_faire[(txt(cp), norm(com))] = com
    if not a_faire:
        return {}
    journal(f"Recherche du code INSEE pour {len(a_faire)} couples commune / code postal...")
    trouves = {}

    # Departements du fichier : ceux des codes postaux et INSEE, sinon ceux
    # des communes trouvees sans ambiguite (evite les homonymes :
    # LOMME != Lhomme (72), Bailleul (59) != Bailleul (80)...).
    deps = Counter(cp[:2] for cp, _ in a_faire if re.fullmatch(r"\d{5}", cp))
    deps.update(ins[:2] for ins in w["_INSEE"] if insee_valide(ins))

    def chercher(nom, cp5):
        out = []
        for r in geocoder_json(f"{nom} {cp5 or ''}".strip(), None, "municipality", 10, tous=True):
            ville = norm(r.get("city"))
            nc = norm(nom)
            sim = difflib.SequenceMatcher(None, nc, ville).ratio()
            # Commune nouvelle / nom long : "TEMPLEUVE" -> "Templeuve-en-Pevele".
            if ville.startswith(nc + " ") and len(nc) >= 4:
                sim = max(sim, 0.9)
            if cp5 and r.get("postcode", "")[:2] != cp5[:2]:
                sim -= 0.3
            if cp5 and r.get("postcode") == cp5:
                sim += 0.1
            if sim >= 0.85:
                out.append((sim, r.get("citycode")))
        return out

    def candidats(cle):
        cp, nc = cle
        cp5 = cp if re.fullmatch(r"\d{5}", cp) else None
        if nc in COMMUNES_ASSOCIEES:
            return [(1.0, COMMUNES_ASSOCIEES[nc])]
        out = chercher(a_faire[cle], cp5)
        if not out:
            # "SAINT POL SUR MER DUNKERQUE", "FORT MARDYCK DUNKERQUE" : commune
            # associee + commune de rattachement dans la meme cellule.
            for nom_a in sorted(COMMUNES_ASSOCIEES, key=len, reverse=True):
                if re.search(rf"\b{nom_a}\b", nc):
                    return [(0.95, COMMUNES_ASSOCIEES[nom_a])]
            # Sinon on essaie les debuts / fins du nom.
            mots = nc.split()
            for n in range(len(mots) - 1, 0, -1):
                for sous in (" ".join(mots[:n]), " ".join(mots[-n:])):
                    if len(sous) >= 4:
                        out = chercher(sous, cp5)
                        if out:
                            return [(s - 0.05, c) for s, c in out]
        if not out and cp5:
            # Nom introuvable : commune deleguee / ancienne -> recherche d'adresse.
            for r in geocoder_json(a_faire[cle], None, None, 5, postcode=cp5, tous=True):
                if r.get("citycode"):
                    out.append((0.85, r.get("citycode")))
                    break
        return out

    with ThreadPoolExecutor(NB_THREADS) as ex:
        cands = {}
        for n, (cle, c) in enumerate(zip(a_faire, ex.map(candidats, list(a_faire))), 1):
            cands[cle] = c
            AVANCEMENT.maj("communes", len(a_faire) + n, 2 * len(a_faire))
    if not deps:
        for c in cands.values():
            exacts = [ins for sim, ins in c if sim >= 0.97]
            if len(exacts) == 1:
                deps[exacts[0][:2]] += 1
    total = sum(deps.values())
    deps_fichier = {d for d, n in deps.items() if total and n / total >= 0.02}
    if deps_fichier:
        journal(f"  departements du fichier : {sorted(deps_fichier)}")
    for cle, c in cands.items():
        dans_dep = [x for x in c if not deps_fichier or x[1][:2] in deps_fichier]
        # Hors des departements du fichier, on n'accepte qu'un nom identique.
        hors = [x for x in c if x not in dans_dep and x[0] >= 0.99]
        choix = sorted(dans_dep or hors, key=lambda x: -x[0])
        trouves[cle] = choix[0][1] if choix else ""
    ok = sum(1 for v in trouves.values() if v)
    journal(f"  -> code INSEE retrouve pour {ok}/{len(trouves)} communes.")
    return trouves


# =============================================================================
# STRUCTURATION / VERIFICATION
# =============================================================================

MOTS_COMPLEMENT = (
    r"APPARTEMENT|APPART|APPT|APT|APP|LOGEMENT|LOGT|LOG|PORTE|ENTREE|ENT|"
    r"BATIMENT|BAT|BT|ESCALIER|ESC|ETAGE|CHAMBRE|BLOC|CAGE|STUDIO|BOITE|BAL|IMMEUBLE"
)
# "APPT 12", "BAT B", "BAT32", "ENTREE A1", "APPARTEMENT N 3", "N 12"...
RE_COMPLEMENT = re.compile(
    r"\b(?:" + MOTS_COMPLEMENT + r")\.?\s*(?:N\s*O?\.?\s*|NUMERO\s*)?(?:\d+[A-Z]?\d*|[A-Z]\s\d+(?=\s+\d)|[A-Z]\d*)?(?=\W|$)"
)
RE_ETAGE = re.compile(r"\b((\d+\s*(ER|EME|E|IER|IEME)|PREMIER|DEUXIEME|TROISIEME|QUATRIEME|CINQUIEME|"
                      r"SIXIEME|SEPTIEME|HUITIEME|NEUVIEME|DIXIEME|DERNIER)\s+ETAGE|"
                      r"REZ\s*DE\s*CHAUSSEE|REZ\s*DE\s*JARDIN|RDC|RCH|RDJ)\b")
# Tout ce qui suit un mot de complement en fin de voie : "GRANDE RUE BATIMENT C P40".
RE_QUEUE_COMPLEMENT = re.compile(r"\s+(?:(?:" + MOTS_COMPLEMENT + r"|RESIDENCE|RES)\b|[-/(]).*$")
DEBUT_COMPLEMENT = (
    "APPARTEMENT", "APPART", "APPT", "APT", "APP", "LOGEMENT", "LOGT", "PORTE", "ENTREE",
    "ENT", "BATIMENT", "BAT", "ESCALIER", "ESC", "ETAGE", "CHAMBRE", "BLOC", "CHEZ", "BP",
    "CS", "CEDEX", "REZ", "RDC", "TOUR", "IMMEUBLE", "PAVILLON", "MAISON", "CCAS", "CADA",
    "SOS", "FOYER", "LOFT", "STUDIO", "BOITE", "C O", "CO", "AUX BONS SOINS", "MAIRIE",
    "ASSOCIATION", "CENTRE", "MECS", "IME", "ITEP", "INTERNAT",
)
DEBUT_LIEU = ("RESIDENCE", "CITE", "DOMAINE", "HAMEAU", "LOTISSEMENT", "CLOS", "PARC",
              "FERME", "QUARTIER", "ZAC", "ZA", "ZI", "LIEU DIT", "LIEUDIT", "CORON", "VILLAGE")
RE_NUM_DEBUT = re.compile(
    r"^(\d{1,5})\s*(BIS|TER|QUATER|[A-H](?![A-Z']))?\s*"
    r"(?:(?:[-/]|ET|A|AU)\s*\d{1,5}\s*(?:BIS|TER|[A-H](?![A-Z']))?\s*)?[,\s.]*(.+)$"
)
RE_NUM_FIN = re.compile(r"^(.*[A-Z].*?)[,\s]+(\d{1,5})\s*(BIS|TER|QUATER|[A-H])?(?:\s*[/-]\s*\d+)?$")
_TYPES_RE = "|".join(sorted((t for t in TYPES_VOIE if len(t) > 2), key=len, reverse=True))
# Numero + type de voie n'importe ou dans la ligne : "LES JARDINS DU BAIL 345 RUE D'ARRAS".
RE_NUM_MILIEU = re.compile(
    r"(?:^|\s)(\d{1,5})\s*(BIS|TER|QUATER|[A-H](?![A-Z']))?[,\s]+((?:" + _TYPES_RE + r")\b.+)$")


def nettoyer_ligne(v):
    s = reparer_texte(txt(v))
    s = re.sub(r"([a-zà-ÿ]{3,})([A-ZÀ-Ý][a-zà-ÿ]{2,})", r"\1 \2", s)   # "DocteurCesar"
    s = s.upper().replace("’", "'").replace("°", " ")
    s = sans_accents(s)
    s = re.sub(r"\([^)]*\)?", " ", s)                       # commentaire entre parentheses
    s = re.sub(r"[\"“”«»;=]", " ", s)
    s = re.sub(r"\.{2,}", " ", s)                            # "86 ... CORON"
    s = re.sub(r"\b(?:RUE|CHEMIN|VOIE|ROUTE|PLACE)\s+DITE?\s+(?=[A-Z])", "", s)   # "RUE DITE LA GRANDE RUE"
    s = re.sub(r"\b(?:B\.?\s?P|C\.?\s?S|TSA)\s*\.?\s*\d+\b(?!\s*(?:BIS|TER)?\s*(?:" + _TYPES_RE + r")\b)|\bCEDEX\b\s*\d*",
               " ", s)   # BP 43, CS 1234 (mais "BP 228 RUE DE PARIS" : 228 = numero)
    s = re.sub(r"(?<=[A-Z])[\s,]+\d{5}$", "", s.strip())     # CP en fin de ligne
    s = re.sub(r"^[^A-Z0-9]+", "", s)                        # "-rue", "... CORON"
    s = re.sub(r"(\d)([A-Z]{3,})", r"\1 \2", s)       # 12RUE -> 12 RUE
    s = re.sub(r"^(?:N|NO|NUM|NUMERO)\.?\s*(?=\d)", "", s)  # "N 12 RUE" -> "12 RUE"
    s = re.sub(r"\s+", " ", s).strip(" ,.-")
    return s


def oter_complements(s):
    s2 = RE_ETAGE.sub(" ", s)
    s2 = RE_COMPLEMENT.sub(" ", s2)
    return re.sub(r"\s+", " ", s2).strip(" ,.-/")


def nettoyer_voie(v):
    v = developper(v)
    # "N/11, RUE BELLEVUE" : parasites chiffres avant le type de voie.
    mots = v.split()
    for i, m in enumerate(mots[1:4], 1):
        if est_type_voie(m.strip(",.")) and all(re.search(r"[\d/,]", x) or len(x) == 1 for x in mots[:i]):
            v = " ".join(mots[i:])
            break
    v = RE_QUEUE_COMPLEMENT.sub("", v) if len(v.split()) > 1 else v
    if len(v) > 40:
        # Libelle bavard : "RUE X PROLONGEE COTE PAIR APRES LE ROND POINT, ACCES PAR..."
        v = v.split(",")[0]
        v = re.split(r"\s(?:COTE|APRES|ACCES|PRES DE|EN FACE|FACE|DERRIERE|SONNER|AU FOND|A COTE|ENTRE)\b", v)[0]
    return re.sub(r"\s+", " ", v).strip(" ,.-/")


def est_type_voie(mot):
    return mot in TYPES_VOIE or developper(mot) in TYPES_VOIE


def premier_mot(v):
    return (v.split() or [""])[0]


def analyser_ligne(s):
    """Retourne (genre, numero, voie)."""
    if not s:
        return "vide", "", ""
    s_net = oter_complements(s)
    if not s_net:
        return "complement", "", ""
    m = RE_NUM_DEBUT.match(s_net)
    m2 = RE_NUM_MILIEU.search(s_net)
    if m and m2 and m2.start() > 0 and not est_type_voie(premier_mot(developper(m.group(3)))):
        # "3102 MCR PROUVOST 7 RUE DU SENTIER" : le vrai numero precede le type de voie.
        return "voie_num", cle_brute(m2), nettoyer_voie(m2.group(3))
    if m and re.search(r"[A-Z]{2,}", m.group(3)):
        voie = nettoyer_voie(m.group(3))
        if not s.startswith(DEBUT_COMPLEMENT) or est_type_voie(premier_mot(voie)):
            return "voie_num", cle_brute(m), voie
    m = RE_NUM_FIN.match(s_net)
    mois = ("JANVIER", "FEVRIER", "MARS", "AVRIL", "MAI", "JUIN", "JUILLET", "AOUT",
            "SEPTEMBRE", "OCTOBRE", "NOVEMBRE", "DECEMBRE")
    if m and est_type_voie(premier_mot(developper(m.group(1)))) and \
            not m.group(1).split()[-1] in mois:
        num = str(int(m.group(2))) + (" " + m.group(3) if m.group(3) else "")
        return "voie_num", num, nettoyer_voie(m.group(1))
    m = RE_NUM_MILIEU.search(s_net)
    if m:
        return "voie_num", cle_brute(m), nettoyer_voie(m.group(3))
    premier = premier_mot(developper(s_net))
    # "MIA, BOULEVARD HENRI DUNANT", "ESCALE - PLACE DE LA REPUBLIQUE".
    m = re.search(r"[,\-]\s*((?:" + _TYPES_RE + r")\b.*[A-Z]{3,}.*)$", developper(s_net))
    if m and (not est_type_voie(premier) or s_net.startswith(DEBUT_LIEU)):
        return "voie", "", nettoyer_voie(m.group(1))
    if s_net.startswith(DEBUT_LIEU):
        return "lieu", "", nettoyer_voie(s_net)
    if est_type_voie(premier):
        return "voie", "", nettoyer_voie(s_net)
    if s.startswith(DEBUT_COMPLEMENT):
        return "complement", "", ""
    if not re.search(r"\d", s_net):
        return "localite", "", developper(s_net)
    return "autre", "", nettoyer_voie(s_net)


def cle_brute(m):
    num = str(int(m.group(1)))
    suf = m.group(2) or ""
    return (num + " " + suf).strip()


def structurer(lignes_adresse, cp, insee, commune, notes=None, alertes=None):
    bruts = [txt(x) for x in lignes_adresse]
    refus = [b for b in bruts if b and (norm(b) in ADRESSES_REFUS or re.fullmatch(r"[?!.\-_/ ]+", b))]
    lignes = [nettoyer_ligne(x) if x not in refus else "" for x in bruts]
    analyses = [analyser_ligne(s) for s in lignes]
    anomalies = list(notes or [])
    # Numero seul sur une ligne, voie sur une autre : "3" + "RUE DE GAND".
    nums_seuls = [i for i, l in enumerate(lignes) if re.fullmatch(r"\d{1,4}( ?(BIS|TER|QUATER|[A-H]))?", l)]
    if nums_seuls and not any(a[0] == "voie_num" for a in analyses):
        for i, a in enumerate(analyses):
            if a[0] == "voie":
                n = re.match(r"(\d+)\s*(.*)", lignes[nums_seuls[0]])
                analyses[i] = ("voie_num", (str(int(n.group(1))) + " " + n.group(2)).strip(), a[2])
                analyses[nums_seuls[0]] = ("vide", "", "")
                anomalies.append("numero et voie sur deux lignes")
                break
    voies_num = [(i, a) for i, a in enumerate(analyses) if a[0] == "voie_num"]
    voies = [(i, a) for i, a in enumerate(analyses) if a[0] == "voie"]
    lieux = [(i, a) for i, a in enumerate(analyses) if a[0] == "lieu"]
    localites = [(i, a) for i, a in enumerate(analyses) if a[0] == "localite"]
    autres = [(i, a) for i, a in enumerate(analyses) if a[0] == "autre"]

    numero, voie, ligne_voie = "", "", None
    if voies_num:
        # Priorite a la ligne dont la voie commence par un type de voie.
        voies_num.sort(key=lambda x: (not est_type_voie(premier_mot(x[1][2])), -x[0]))
        ligne_voie, (_, numero, voie) = voies_num[0]
        if len(voies_num) > 1:
            anomalies.append("plusieurs lignes numero+voie")
    elif voies:
        ligne_voie, (_, _, voie) = voies[-1]
        anomalies.append("numero absent")
    elif lieux:
        ligne_voie, (_, _, voie) = lieux[-1]
        anomalies.append("numero absent")
    elif autres:
        ligne_voie, (_, _, voie) = autres[-1]
        anomalies.append("voie non reconnue")
    else:
        anomalies.append("voie absente")

    alternatives = []
    # Voie coupee sur deux lignes : "8 RUE DU PROFESSEUR" + "CHRISTIAN CABROL".
    if ligne_voie is not None and ligne_voie + 1 < len(analyses) and \
            analyses[ligne_voie + 1][0] in ("localite", "autre") and voie and \
            voie.split()[-1] in TITRES | {"DU", "DE", "DES", "LA", "LE", "D", "L", "AUX", "AU"}:
        voie = f"{voie} {analyses[ligne_voie + 1][2]}"
        analyses[ligne_voie + 1] = ("vide", "", "")
        anomalies.append("voie sur deux lignes")
    for i, a in enumerate(analyses):
        if i != ligne_voie and a[0] in ("voie_num", "voie", "lieu", "autre") and \
                re.search(r"[A-Z]{3,}", a[2]):
            alternatives.append((a[1], a[2]))
    lieu_dit = " ".join(a[2] for i, a in localites + lieux if i != ligne_voie)
    commune_n = norm(commune)
    if lieu_dit and norm(lieu_dit) == commune_n:
        lieu_dit = ""
    complement = " ".join(lignes[i] for i, a in enumerate(analyses)
                          if a[0] == "complement" or (i != ligne_voie and a[0] in ("lieu", "autre")))

    insee = code_insee(insee)
    insee = ALIASES_COMMUNES.get(insee, insee)
    cp = txt(cp)
    cp_fr = bool(re.fullmatch(r"\d{5}", cp or ""))
    sans_commune = not insee_valide(insee) and not norm(commune) and not cp
    hors_france = bool(cp and not cp_fr) or \
        bool(re.search(r"\b(BELGIQUE|BELGIUM|BELGIE|LUXEMBOURG|ALLEMAGNE|PAYS BAS|\d{4} [A-Z]|L ?\d{4})\b", norm(commune)))
    if refus and not voie:
        anomalies.append(f"adresse inexploitable ({refus[0]})")
    if hors_france:
        anomalies.append("code commune/postal non francais")
    elif sans_commune:
        anomalies.append("ni commune, ni code postal, ni code INSEE")
    elif not insee_valide(insee):
        anomalies.append("code INSEE introuvable : recherche sur le nom de commune / code postal")
        insee = ""
    if numero and int(re.match(r"\d+", numero).group(0)) == 0:
        anomalies.append("numero 0")
        numero = ""
    adresse = f"{numero} {voie}".strip()
    return {
        "numero": numero, "voie": voie, "complement": complement, "lieu_dit": lieu_dit,
        "alternatives": alternatives, "anomalies": anomalies, "insee": insee, "cp": cp,
        "commune": txt(commune), "hors_france": hors_france, "adresse_structuree": adresse,
        "sans_commune": sans_commune, "refus": bool(refus) and not voie, "alertes": list(alertes or []),
        "lignes_brutes": [b for b in bruts if b],
    }

# =============================================================================
# API BAN / GEOPLATEFORME
# =============================================================================


class Limiteur:
    def __init__(self, par_seconde):
        self.intervalle = 1.0 / par_seconde
        self.verrou = threading.Lock()
        self.prochain = 0.0

    def attendre(self):
        with self.verrou:
            maintenant = time.monotonic()
            attente = self.prochain - maintenant
            self.prochain = max(maintenant, self.prochain) + self.intervalle
        if attente > 0:
            time.sleep(attente)


LIMITEUR = Limiteur(REQ_PAR_SECONDE)
UA = {"User-Agent": "CD59-geocodage-excel/1.0"}


class Connexions(threading.local):
    """Une connexion HTTPS persistante par thread et par hote (keep-alive) : evite une
    poignee de main TLS par requete, soit environ la moitie du temps de chaque appel.
    Passe par le proxy HTTPS de l'environnement s'il y en a un."""

    def __init__(self):
        self.par_hote = {}

    def ouvrir(self, hote, timeout):
        import http.client
        import ssl
        proxy = urllib.request.getproxies().get("https")
        if proxy and not urllib.request.proxy_bypass(hote):
            p = urllib.parse.urlparse(proxy if "://" in proxy else "http://" + proxy)
            c = http.client.HTTPSConnection(p.hostname, p.port or 8080, timeout=timeout,
                                            context=ssl.create_default_context())
            en_tetes = {}
            if p.username:
                import base64
                jeton = base64.b64encode(f"{urllib.parse.unquote(p.username)}:"
                                         f"{urllib.parse.unquote(p.password or '')}".encode()).decode()
                en_tetes["Proxy-Authorization"] = "Basic " + jeton
            c.set_tunnel(hote, 443, headers=en_tetes)
        else:
            c = http.client.HTTPSConnection(hote, timeout=timeout, context=ssl.create_default_context())
        self.par_hote[hote] = c
        return c

    def envoyer(self, req, timeout):
        import gzip
        import http.client
        u = urllib.parse.urlsplit(req.full_url)
        chemin = u.path + ("?" + u.query if u.query else "")
        en_tetes = {**dict(req.header_items()), "Accept-Encoding": "gzip", "Connection": "keep-alive"}
        for essai in (1, 2):      # connexion fermee par le serveur entre deux requetes : on rouvre
            c = self.par_hote.get(u.netloc) or self.ouvrir(u.netloc, timeout)
            c.timeout = timeout
            if c.sock is not None:
                c.sock.settimeout(timeout)
            try:
                c.request(req.get_method(), chemin, body=req.data, headers=en_tetes)
                rep = c.getresponse()
                corps = rep.read()
            except (http.client.RemoteDisconnected, http.client.CannotSendRequest, http.client.BadStatusLine,
                    ConnectionError, OSError) as exc:
                c.close()
                self.par_hote.pop(u.netloc, None)
                if essai == 2 or isinstance(exc, TimeoutError):
                    raise
                continue
            if rep.getheader("Content-Encoding", "").lower() == "gzip":
                corps = gzip.decompress(corps)
            if rep.getheader("Connection", "").lower() == "close":
                c.close()
                self.par_hote.pop(u.netloc, None)
            if rep.status >= 400:
                raise urllib.error.HTTPError(req.full_url, rep.status, rep.reason, rep.headers, io.BytesIO(corps))
            return corps


CONNEXIONS = Connexions()


def http(req, timeout=TIMEOUT):
    derniere = None
    for tentative in range(1, NB_TENTATIVES + 1):
        try:
            LIMITEUR.attendre()
            return CONNEXIONS.envoyer(req, timeout)
        except urllib.error.HTTPError as exc:
            derniere = f"HTTP {exc.code}"
            if exc.code == 429:
                time.sleep(5 * tentative)
                continue
            if exc.code in (400, 404, 413):
                raise
            # 504 "The request is taking too long" : la Geoplateforme le renvoie de
            # facon systematique pour certaines requetes nationales (type=housenumber
            # sans citycode, voie inexistante). Une seule nouvelle tentative, sinon
            # la passe 5 perd ~30 s par adresse en relances inutiles.
            if exc.code == 504 and tentative >= 2:
                raise
        except Exception as exc:
            derniere = f"{type(exc).__name__}: {exc}"
        time.sleep(PAUSE_REESSAI * tentative)
    raise RuntimeError(derniere)


def resultat_vide():
    return {"type": None}


def depuis_props(lon, lat, p):
    return {
        "type": p.get("type") or None, "score": float(p.get("score") or 0),
        "label": txt(p.get("label")), "numero": txt(p.get("housenumber")),
        "voie": txt(p.get("street") or p.get("name")), "citycode": code_insee(p.get("citycode")),
        "oldcitycode": code_insee(p.get("oldcitycode")), "postcode": txt(p.get("postcode")),
        "city": txt(p.get("city")), "id": txt(p.get("id")),
        "lon": float(lon) if lon not in (None, "") else None,
        "lat": float(lat) if lat not in (None, "") else None,
    }


def q_propre(q):
    """La BAN refuse une requete > 200 caracteres ou qui ne commence pas par
    une lettre / un chiffre."""
    q = re.sub(r"\s+", " ", txt(q))
    q = re.sub(r"^[^0-9A-Za-zÀ-ÿ]+", "", q)
    return q[:200].strip()


def geocoder_csv(requetes, url, etape=None, deja=0, total=None):
    """requetes : liste de dict {id, q, citycode?}. Retour {id: resultat}.
    etape / deja / total : pour l'affichage de la progression."""
    total = total or len(requetes)
    sortie = {}
    requetes = [dict(r, q=q_propre(r["q"])) for r in requetes]
    for debut in range(0, len(requetes), TAILLE_LOT_CSV):
        lot = requetes[debut:debut + TAILLE_LOT_CSV]
        tampon = io.StringIO()
        w = csv.writer(tampon)
        w.writerow(["id", "q", "citycode"])
        for r in lot:
            w.writerow([r["id"], r["q"], r.get("citycode", "")])
        borne = uuid.uuid4().hex
        corps = []
        champs = [("columns", "q")]
        if any(r.get("citycode") for r in lot):
            champs.append(("citycode", "citycode"))
        for nom, val in champs:
            corps.append(f"--{borne}\r\nContent-Disposition: form-data; name=\"{nom}\"\r\n\r\n{val}\r\n")
        corps.append(f"--{borne}\r\nContent-Disposition: form-data; name=\"data\"; filename=\"lot.csv\"\r\n"
                     f"Content-Type: text/csv\r\n\r\n")
        donnees = "".join(corps).encode("utf-8") + tampon.getvalue().encode("utf-8") + \
            f"\r\n--{borne}--\r\n".encode("utf-8")
        req = urllib.request.Request(url, data=donnees, method="POST", headers={
            **UA, "Content-Type": f"multipart/form-data; boundary={borne}"})
        t0 = time.time()
        try:
            brut = http(req).decode("utf-8-sig")
        except Exception as exc:
            journal(f"  lot CSV {debut}-{debut + len(lot)} en echec ({exc}) : bascule en JSON unitaire.")
            for r in lot:
                sortie[r["id"]] = geocoder_json(r["q"], r.get("citycode"))
            continue
        for ligne in csv.DictReader(io.StringIO(brut)):
            p = {k[7:] if k.startswith("result_") else k: v for k, v in ligne.items()}
            if not ligne.get("result_type"):
                sortie[ligne["id"]] = resultat_vide()
                continue
            p["type"] = ligne.get("result_type")
            sortie[ligne["id"]] = depuis_props(ligne.get("longitude"), ligne.get("latitude"), p)
        if FICHIER_JOURNAL:
            with FICHIER_JOURNAL.open("a", encoding="utf-8") as f:
                f.write(f"  lot CSV {debut + len(lot)}/{len(requetes)} ({time.time() - t0:.0f} s)\n")
        if etape:
            AVANCEMENT.maj(etape, deja + debut + len(lot), total, force=True)
    return sortie


CACHE_JSON = {}


def geocoder_json(q, citycode=None, type_=None, limit=1, postcode=None, tous=False, lat=None, lon=None,
                  autocomplete=0):
    q = q_propre(q)
    if not q or len(q) < 3:
        return [] if tous else resultat_vide()
    params = {"q": q, "limit": limit, "autocomplete": autocomplete}
    if citycode:
        params["citycode"] = citycode
    if type_:
        params["type"] = type_
    if postcode:
        params["postcode"] = postcode
    if lat is not None and lon is not None:
        params["lat"], params["lon"] = round(lat, 4), round(lon, 4)
    cle = json.dumps(params, sort_keys=True)
    if cle not in CACHE_JSON:
        url = APIS[API]["search"] + "?" + urllib.parse.urlencode(params)
        try:
            data = json.loads(http(urllib.request.Request(url, headers=UA), timeout=60))
            CACHE_JSON[cle] = [depuis_props(*(f.get("geometry") or {}).get("coordinates", [None, None])[:2],
                                            f.get("properties") or {}) for f in data.get("features") or []]
        except Exception:
            return [] if tous else resultat_vide()
    res = CACHE_JSON[cle]
    if tous:
        return res
    return res[0] if res else resultat_vide()

# =============================================================================
# CONTROLE DE FIABILITE (logique du script d'origine, etendue)
# =============================================================================


def distance_km(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 12742 * math.asin(math.sqrt(a))


def meme_commune(s, r):
    if not s["insee"]:
        return difflib.SequenceMatcher(None, norm(s["commune"]), norm(r.get("city"))).ratio() >= 0.85
    return s["insee"] in (r.get("citycode"), r.get("oldcitycode")) or \
        ALIASES_COMMUNES.get(r.get("citycode"), "") == s["insee"]


def evaluer(s, r, numero=None, voie=None):
    """Retourne (rang, precision, fiabilite, motif, similarite)."""
    rang, precision, fiab, motif, sim = _evaluer2(s, r, numero, voie)
    if rang > 0 and s.get("alertes"):
        fiab = "a verifier"
        motif += " ; " + " ; ".join(s["alertes"])
    return (rang, precision, fiab, motif, sim)


def _evaluer2(s, r, numero=None, voie=None):
    rang, precision, fiab, motif, sim = _evaluer(s, r, numero, voie)
    sans_insee_douteux = not s["insee"] and not (s["cp"] and r.get("postcode") == s["cp"])
    if rang <= 0 or precision == "municipality":
        if rang > 0 and sans_insee_douteux:
            fiab, motif = "a verifier", motif + " ; commune identifiee par son nom (pas de code INSEE)"
        return (rang, precision, fiab, motif, sim)
    # Commune deleguee entre parentheses dans la BAN : "Rue Kuhlmann (Lomme)".
    m = re.search(r"\(([^)]*)\)", r.get("voie") or r.get("label") or "")
    if m:
        deleguee = norm(m.group(1))
        attendu = norm(s["lieu_dit"]) + " " + norm(s["commune"])
        if deleguee and deleguee != norm(r.get("city")) and re.search(rf"\b{re.escape(deleguee)}\b", attendu):
            # "HELLEMMES-LILLE" : "Rue Pierre Curie (Hellemmes)" plutot que "(Lille)".
            rang += 0.01
        if deleguee and deleguee not in attendu and not any(
                w in attendu.split() for w in deleguee.split() if len(w) > 3):
            # Le code postal departage les communes deleguees (Lomme 59160...).
            autre_nommee = any(re.search(rf"\b{k}\b", attendu) for k in COMMUNES_ASSOCIEES)
            if r.get("postcode") == s["cp"] and not autre_nommee:
                # Le code postal du fichier designe bien cette commune deleguee.
                rang -= 0.3
                motif += f" ; voie situee a {m.group(1)} (coherent avec le code postal {s['cp']})"
            else:
                rang -= 1
                if fiab == "fiable":
                    fiab = "a verifier"
                motif += f" ; BAN situe la voie a {m.group(1)}"
    if s["cp"] and r.get("postcode") and r.get("postcode") != s["cp"]:
        rang -= 0.5
        appartient = cp_de_la_commune(s["cp"], r.get("citycode")) if re.fullmatch(r"\d{5}", s["cp"]) else None
        if appartient is False:
            rang -= 0.5
            if fiab == "fiable":
                fiab = "a verifier"
            motif += f" ; code postal {s['cp']} du fichier n'est pas celui de {r.get('city')} (BAN : {r.get('postcode')})"
        elif appartient is None:
            motif += f" ; code postal {s['cp']} inconnu de la BAN (CEDEX / boite postale ?), BAN : {r.get('postcode')}"
        else:
            motif += f" ; code postal BAN {r.get('postcode')} different de {s['cp']}"
    if sans_insee_douteux and fiab == "fiable":
        fiab, motif = "a verifier", motif + " ; commune identifiee par son nom (pas de code INSEE)"
    return (rang, precision, fiab, motif, sim)


def _evaluer(s, r, numero=None, voie=None):
    numero = s["numero"] if numero is None else numero
    voie = s["voie"] if voie is None else voie
    t = r.get("type")
    if not t or r.get("lon") is None:
        return (0, None, "", "aucun resultat", 0)
    if not meme_commune(s, r) and r.get("postcode") != s["cp"]:
        return (0, None, "", f"autre commune ({r.get('city')})", 0)
    sim = similarite(voie, r.get("voie")) if t in ("housenumber", "street") else \
        similarite(voie, r.get("voie") or r.get("label"))
    score = r.get("score") or 0
    if t == "housenumber":
        num_ok = cle_numero(numero) == cle_numero(r.get("numero"))
        base_ok = numero_base(numero) and numero_base(numero) == numero_base(r.get("numero"))
        if (num_ok or base_ok) and sim >= SEUIL_SIMILARITE_VOIE and score >= SEUIL_SCORE_BAN:
            return (60 + sim - (0 if num_ok else 0.05), "housenumber", "fiable",
                    "conforme" if num_ok else "suffixe (bis/ter/lettre) ignore", sim)
        if (num_ok or base_ok) and sim >= SEUIL_SIMILARITE_VOIE and score >= SEUIL_SCORE_MIN:
            return (55 + sim, "housenumber", "fiable", f"score BAN faible ({score:.2f}) mais numero et voie conformes", sim)
        if (num_ok or base_ok) and sim >= SEUIL_SIMILARITE_MIN:
            ta, tb = type_strict(voie), type_strict(r.get("voie"))
            if ta and tb and ta != tb and not (s["cp"] and r.get("postcode") == s["cp"]):
                # "59 BOULEVARD DE METZ" -> "59 Rue du Metz" : la voie exacte
                # (a la rue) est preferee a un numero sur une autre voie.
                return (40.9, "housenumber", "a verifier", f"type de voie different ({r.get('voie')})", sim)
            if ta and tb and ta != tb:
                return (50 + sim, "housenumber", "a verifier",
                        f"type de voie different ({r.get('voie')}), meme code postal", sim)
            return (50 + sim, "housenumber", "a verifier", f"voie approchante ({r.get('voie')})", sim)
        if sim >= SEUIL_SIMILARITE_VOIE:
            # Bonne voie, mauvais numero : on garde la rue (pas le numero voisin).
            return (40 + sim, "street", "fiable" if score >= SEUIL_SCORE_MIN else "a verifier",
                    f"numero {numero or '-'} absent de la BAN, numero le plus proche {r.get('numero')}", sim)
        return (0, None, "", f"voie differente ({r.get('voie')})", sim)
    if t == "street":
        if sim >= SEUIL_SIMILARITE_VOIE:
            return (40 + sim, "street", "fiable",
                    "numero absent de la BAN" if numero else "pas de numero dans l'adresse", sim)
        if sim >= SEUIL_SIMILARITE_MIN:
            return (35 + sim, "street", "a verifier", f"voie approchante ({r.get('voie')})", sim)
        return (0, None, "", f"voie differente ({r.get('voie')})", sim)
    if t == "locality":
        if sim >= SEUIL_SIMILARITE_MIN:
            return (30 + sim, "locality", "fiable" if sim >= SEUIL_SIMILARITE_VOIE else "a verifier",
                    "lieu-dit", sim)
        return (0, None, "", f"lieu-dit different ({r.get('voie')})", sim)
    if t == "municipality":
        return (10, "municipality", "fiable", "commune seule", 0)
    return (0, None, "", f"type {t}", 0)


# =============================================================================
# CHAINE DE TRAITEMENT
# =============================================================================


def variantes(s):
    """Requetes alternatives (q, citycode, numero_attendu, voie_attendue, nom)."""
    num, voie, ins = s["numero"], s["voie"], s["insee"]
    out = []
    if voie:
        base = f"{num} {voie}".strip()
        out.append((f"{base} {s['cp']} {s['commune']}", None, num, voie, "sans filtre INSEE + CP commune"))
        if s["lieu_dit"]:
            out.append((f"{base} {s['lieu_dit']}", ins, num, voie, "avec commune deleguee/lieu-dit"))
        mots = voie.split()
        if len(mots) > 1 and est_type_voie(mots[0]):
            out.append((f"{num} {' '.join(mots[1:])}".strip(), ins, num, voie, "voie sans type"))
        nb = numero_base(num)
        if num and nb != num.replace(" ", ""):
            out.append((f"{nb} {voie}", ins, num, voie, "numero sans suffixe"))
        sans_art = re.sub(r"\b(DE LA|DE L|DES|DU|DE|D|L|LA|LE|LES)\b ", "", voie)
        if sans_art != voie:
            out.append((f"{num} {sans_art}".strip(), ins, num, voie, "voie sans articles"))
    for anum, avoie in s["alternatives"][:2]:
        n2 = anum or num
        out.append((f"{n2} {avoie}".strip(), ins, n2, avoie, "autre ligne d'adresse"))
    return out


def meilleur(s, candidats):
    """candidats : liste de (resultat, numero_attendu, voie_attendue, passe)."""
    best, rue_sure = None, None
    for r, n, v, passe in candidats:
        ev = evaluer(s, r, n, v)
        if ev[0] > 0 and (best is None or (ev[0], r.get("score") or 0) > (best[0][0], best[1].get("score") or 0)):
            best = (ev, r, passe)
        if ev[0] > 0 and ev[1] == "street" and ev[2] == "fiable" and \
                similarite(s["voie"], r.get("voie")) >= SEUIL_SIMILARITE_VOIE and \
                (not s["cp"] or r.get("postcode") == s["cp"]) and \
                (rue_sure is None or ev[0] > rue_sure[0][0]):
            rue_sure = (ev, r, passe)
    # Un numero sur une AUTRE voie (nom de residence, voie approchante...)
    # ne l'emporte pas sur la voie du fichier, trouvee de facon sure :
    # "RESIDENCE JEAN BART, 9 BD DE L ESPERANCE" -> Bd de l'Esperance (a la rue),
    # pas "9 Rue Jean Bart".
    if best and rue_sure and best[0][1] == "housenumber" and best[0][2] == "a verifier" and \
            best[0][3].startswith(("voie approchante", "type de voie different")):
        (rang, prec, fiab, motif, sim), r, passe = rue_sure
        motif += f" ; numero trouve seulement sur une autre voie ({best[1].get('label')}), ecarte"
        best = ((rang, prec, fiab, motif, sim), r, passe)
    return best


def est_final(best):
    # Un code postal BAN different (Lille / Hellemmes / Lomme...) : on cherche
    # encore, la meme voie peut exister dans la commune associee du fichier.
    return best is not None and best[0][1] == "housenumber" and best[0][2] == "fiable" and \
        "code postal" not in best[0][3]


# =============================================================================
# PASSE 6 : REPRISE PAR IA (optionnelle, --ia)
# =============================================================================
# L'IA ne fournit jamais de coordonnees : elle propose une adresse corrigee,
# que la BAN doit confirmer avec les controles habituels (meilleur/evaluer).
# Toute localisation obtenue ainsi reste "a verifier" (statut "Corrige par IA").


def a_reprendre_ia(s, b):
    if s["hors_france"] or s["sans_commune"] or s["refus"] or not s.get("lignes_brutes"):
        return False
    if b is None:                       # non localise
        return True
    if b[0][2] != "fiable":             # a verifier
        return True
    # Rue saisie mais la BAN ne trouve que la commune (ou un lieu-dit) : adresse non
    # trouvee en pratique. Un lieu-dit saisi et trouve comme tel n'est pas repris.
    return b[0][1] == "municipality" or (b[0][1] == "locality" and bool(s["voie"]))


def voies_connues(s, maxi=15):
    """Voies et lieux-dits BAN de la commune proches de l'adresse saisie : l'IA
    choisit de preference parmi eux (limite les inventions)."""
    if not s["insee"]:
        return []
    requetes = [s["voie"], nom_sans_type(s["voie"]), s["lieu_dit"]]
    requetes += [a[1] for a in s["alternatives"][:2]]
    if not any(requetes):
        requetes = [" ".join(s["lignes_brutes"])]
    # La recherche plein texte de la BAN ne tolere pas toutes les fautes
    # ("GUYEMER" ne trouve rien) : on interroge aussi par prefixe des mots
    # les plus longs ("GUY" -> "Rue Georges Guynemer").
    mots = sorted({m for m in nom_sans_type(s["voie"] or s["lieu_dit"]).split() if len(m) >= 5},
                  key=len, reverse=True)[:2]
    requetes += [m[:3] for m in mots] + [m[:5] for m in mots]
    reference = s["voie"] or s["lieu_dit"] or " ".join(s["lignes_brutes"])
    noms = {}
    for q in dict.fromkeys(x for x in requetes if x and len(x) >= 3):
        for type_ in ("street", "locality"):
            for r in geocoder_json(q, s["insee"], type_, 10, tous=True, autocomplete=1):
                v = r.get("voie") or r.get("label")
                if v and v not in noms:
                    noms[v] = similarite(reference, v)
    return [v for v, _ in sorted(noms.items(), key=lambda x: -x[1])][:maxi]


def confirmer_proposition_ia(s, c):
    """Renvoie la proposition de l'IA a la BAN. Retour (meilleur, s2, note)."""
    numero, voie, lieu = txt(c.get("numero")), txt(c.get("voie")), txt(c.get("lieu_dit"))
    cp = txt(c.get("code_postal")) or s["cp"]
    commune = txt(c.get("commune")) or s["commune"]
    insee, note = s["insee"], ""
    if (s["commune"] and norm(commune) != norm(s["commune"])) or (s["cp"] and cp != s["cp"]):
        m = geocoder_json(commune or cp, None, "municipality", 1,
                          postcode=cp if re.fullmatch(r"\d{5}", cp) else None)
        insee = m.get("citycode") or ""
        note = f"commune/code postal corriges par l'IA ({s['cp']} {s['commune']} -> {cp} {commune})"
    s2 = structurer([f"{numero} {voie}".strip(), lieu], cp, insee, commune)
    sfx = "" if s2["insee"] else f" {s2['cp']} {s2['commune']}"
    cand = []
    if s2["numero"] and s2["voie"]:
        cand += [(r, s2["numero"], s2["voie"], "6-IA") for r in
                 geocoder_json(s2["adresse_structuree"] + sfx, s2["insee"] or None, "housenumber", 10, tous=True)]
    if s2["voie"]:
        cand += [(r, s2["numero"], s2["voie"], "6-IA") for r in
                 geocoder_json(s2["voie"] + sfx, s2["insee"] or None, "street", 5, tous=True)]
    lieu2 = s2["lieu_dit"] or ("" if s2["numero"] else s2["voie"])
    if lieu2:
        cand += [(r, "", lieu2, "6-IA") for r in
                 geocoder_json(lieu2 + sfx, s2["insee"] or None, "locality", 3, tous=True)]
    return meilleur(s2, cand), s2, note


def ressemblance_voie(saisie, proposee):
    """Meilleure ressemblance entre le libelle complet et le nom principal (dernier
    mot significatif) : 'RUE GUYEMER' / 'Rue Georges Guynemer' -> GUYEMER/GUYNEMER."""
    a, b = nom_sans_type(saisie).split(), nom_sans_type(proposee).split()
    principal = difflib.SequenceMatcher(None, a[-1], b[-1]).ratio() if a and b else 0
    return max(similarite(saisie, proposee), principal)


COLONNES_IA = ["decision_ia", "proposition_ia", "viabilite_ia", "explication_ia",
               "proposition_ia_2", "viabilite_ia_2", "explication_ia_2",
               "proposition_ia_3", "viabilite_ia_3", "explication_ia_3"]


def viabilite(s, prop, b):
    """Taux de viabilite (0-100) d'une proposition IA apres controle BAN.

    Combine : le score de la BAN sur l'adresse proposee, la ressemblance entre la voie
    saisie et la voie trouvee (l'IA ne doit pas "deplacer" l'adresse), la confiance de
    l'IA, et la precision obtenue par rapport a celle que l'adresse permettait."""
    if not b:
        return 0
    (rang, prec, fiab, motif, sim), r, _ = b
    if prec == "municipality":
        return 0
    voulu_num = bool(s["numero"]) or bool(txt(prop.get("numero")))
    facteur = {"housenumber": 1.0,
               "street": 0.85 if voulu_num else 1.0,
               "locality": 0.95 if not (s["voie"] or txt(prop.get("voie"))) else 0.7}.get(prec, 0.5)
    saisie = s["voie"] or s["lieu_dit"] or " ".join(s["lignes_brutes"])
    trouve = r.get("voie") or r.get("label") or ""
    ress = ressemblance_voie(saisie, trouve) if saisie and trouve else 0.5
    score_ban = float(r.get("score") or 0)
    conf = prop.get("confiance", 40) / 100
    v = 100 * facteur * (0.35 * score_ban + 0.35 * ress + 0.30 * conf)
    if fiab != "fiable":
        v -= 5                              # la BAN elle-meme emet une reserve
    if ress < 0.5:
        v = min(v, SEUIL_IA_APPLIQUEE - 1)  # voie tres differente : jamais appliquee d'office
    return max(0, min(100, int(round(v))))


def decider(exploitable, explication, notees, plus_precis, deja_trouve, validation=""):
    """Decision sur les propositions notees [(viabilite, prop, b, note)] triees.

    plus_precis(b) : la proposition est au moins aussi precise que le resultat actuel ;
    deja_trouve(b) : c'est le resultat actuel. validation : "oui" / "non" saisi par
    l'agent humain dans l'Excel de reprise (vide = regle des seuils).
    Retour (categorie, texte de decision, b a appliquer ou None)."""
    validation = norm(validation)
    if validation in ("NON", "N", "REFUS", "REFUSE", "REJET", "REJETEE"):
        return "refusee", "refusee par l'agent, resultat non modifie", None
    if not exploitable:
        return "inexploitable", "adresse jugee inexploitable" + (f" : {explication}" if explication else ""), None
    v, prop, b, note = notees[0] if notees else (0, None, None, "")
    precis = bool(b) and b[0][1] in ("housenumber", "street", "locality")
    if validation in ("OUI", "O", "VALIDE", "VALIDEE", "OK") and precis and v > 0:
        if deja_trouve(b):
            return "confirme", f"confirme le resultat actuel (viabilite {v} %, validee par l'agent)", None
        return "appliquee", f"appliquee (viabilite {v} %, validee par l'agent)", b
    second = next((x for x in notees[1:] if x[2] and not (b and x[2][1].get("id") == b[1].get("id"))), None)
    if second and v >= SEUIL_IA_APPLIQUEE and v - second[0] < ECART_IA_AMBIGU:
        return "suggestion", (f"ambigue : {v} % et {second[0]} % pour deux adresses differentes, "
                              f"resultat non modifie, a trancher par l'agent"), None
    if b and v >= SEUIL_IA_APPLIQUEE and plus_precis(b) and not deja_trouve(b):
        return "appliquee", f"appliquee (viabilite {v} %), a valider", b
    if b and v >= SEUIL_IA_APPLIQUEE:
        return "confirme", f"confirme le resultat actuel (viabilite {v} %)", None
    if v >= SEUIL_IA_SUGGESTION:
        return "suggestion", f"suggestion a valider (viabilite {v} %), resultat non modifie", None
    return "aucune", "aucune proposition viable", None


def colonnes_propositions(notees):
    """Colonnes de restitution proposition_ia / viabilite_ia / explication_ia (1 a 3)."""
    info = {}
    for n, (v, prop, b, note) in enumerate(notees[:3], 1):
        texte = " ".join(x for x in (txt(prop.get("numero")), txt(prop.get("voie")),
                                     txt(prop.get("lieu_dit")), txt(prop.get("code_postal")),
                                     txt(prop.get("commune"))) if x)
        trouve = b[1].get("label") if b else ""
        sfx = "" if n == 1 else f"_{n}"
        info[f"proposition_ia{sfx}"] = trouve or texte
        info[f"viabilite_ia{sfx}"] = v
        info[f"explication_ia{sfx}"] = txt(prop.get("explication")) + (
            "" if b else " (non trouvee par la BAN)") + (f" ; {note}" if note else "")
    return info


def noter_propositions(s, propositions):
    """Chaque proposition est renvoyee a la BAN puis notee ; tri par viabilite."""
    notees = []
    for prop in propositions:
        b, _, note = confirmer_proposition_ia(s, prop)
        notees.append((viabilite(s, prop, b), prop, b, note))
    notees.sort(key=lambda x: -x[0])
    return notees


def motif_ia(v, prop, b, note, origine="IA"):
    (rang, prec, fiab, motif, sim), r, _ = b
    return (f"adresse corrigee par {origine} (viabilite {v} %, confiance IA {prop['confiance']} %) : "
            f"{r.get('label')} ; controle BAN : {motif}" + (f" ; {note}" if note else ""))


def passe_ia(uniques, resultats):
    """Reprise IA des adresses "a verifier" et "non localisees".

    Pour chaque adresse, l'IA propose 1 a 3 restructurations ; chacune est renvoyee a la
    BAN puis notee (taux de viabilite, 0-100). La meilleure est appliquee si elle atteint
    SEUIL_IA_APPLIQUEE, sinon les propositions >= SEUIL_IA_SUGGESTION sont restituees a
    l'agent. Modifie `resultats` en place ; retourne {cle: colonnes IA de restitution}."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import ia_reprise  # noqa: E402  (charge seulement si --ia)

    cibles = [k for k, s in uniques.items() if a_reprendre_ia(s, resultats[k])]
    journal(f"Passe 6 (reprise IA) : {len(cibles)} adresses a verifier ou non localisees...")
    if not cibles:
        return {}
    ids = {f"a{i}": k for i, k in enumerate(cibles)}
    with ThreadPoolExecutor(NB_THREADS) as ex:
        voies = dict(zip(ids, ex.map(lambda k: voies_connues(uniques[k]), ids.values())))
    AVANCEMENT.maj("passe6", len(cibles) // 4, len(cibles), force=True)
    demandes = []
    for i, k in ids.items():
        s, b = uniques[k], resultats[k]
        demandes.append({"id": i, "lignes": s["lignes_brutes"], "code_postal": s["cp"],
                         "commune": s["commune"] or (insee_existe(s["insee"])[1] if s["insee"] else ""),
                         "resultat_actuel": (b[1].get("label") + " (" + b[0][3] + ")") if b else "aucun",
                         "voies_ban": voies[i]})
    try:
        props = ia_reprise.proposer(demandes, journal=journal)
    except Exception as exc:  # IA indisponible : le traitement continue sans elle.
        journal(f"  IA indisponible ({exc}) : passe 6 ignoree, resultats des passes 1 a 5 conserves.")
        return {k: {"decision_ia": f"IA indisponible : {exc}"} for k in ids.values()}
    AVANCEMENT.maj("passe6", len(cibles) // 2, len(cibles), force=True)

    def evaluer_propositions(i):
        c = props.get(i)
        if not c:
            return i, None, []
        return i, c, noter_propositions(uniques[ids[i]], c["propositions"])

    infos = {}
    nb = Counter()
    with ThreadPoolExecutor(NB_THREADS) as ex:
        for i, c, notees in ex.map(evaluer_propositions, ids):
            k = ids[i]
            if not c:
                continue
            info = colonnes_propositions(notees)
            ancien = resultats[k]
            cat, texte, b = decider(
                c["exploitable"], c.get("explication"), notees,
                plus_precis=lambda b: b[0][0] >= (ancien[0][0] if ancien else 0),
                deja_trouve=lambda b: bool(ancien and b[1].get("id") and b[1].get("id") == ancien[1].get("id")))
            info["decision_ia"] = texte
            nb[cat] += 1
            if b:
                v, prop, _, note = notees[0]
                (rang, prec, fiab, motif, sim), r, _ = b
                resultats[k] = ((rang, prec, "a verifier", motif_ia(v, prop, b, note), sim), r, "6-IA")
            infos[k] = info
    AVANCEMENT.maj("passe6", len(cibles), len(cibles), force=True)
    journal(f"  -> {nb['appliquee']} appliquees, {nb['suggestion']} suggestions a valider, "
            f"{nb['confirme']} confirmations, {nb['aucune']} sans proposition viable, "
            f"{nb['inexploitable']} inexploitables.")
    return infos


def traiter(df, col_lignes, col_cp, col_insee, col_commune, max_lignes=None):
    if max_lignes:
        df = df.head(max_lignes).copy()
    journal("Structuration et verification des adresses...")
    struct = []
    for no, (_, r) in enumerate(df.iterrows(), 1):
        struct.append(structurer([r[c] for c in col_lignes], r[col_cp] if col_cp else "",
                                 r[col_insee] if col_insee else "", r[col_commune] if col_commune else "",
                                 r.get("_NOTES"), r.get("_ALERTES")))
        AVANCEMENT.maj("structuration", no, len(df))
    cles = [f"{s['adresse_structuree']}|{s['insee']}|{s['lieu_dit']}|{s['cp']}|{'/'.join(s['alertes'])}|"
            f"{s['refus']}|{s['sans_commune']}|{norm(s['commune']) if not s['insee'] else ''}" for s in struct]
    uniques = {}
    for k, s in zip(cles, struct):
        uniques.setdefault(k, s)
    journal(f"{len(df)} lignes, {len(uniques)} adresses distinctes.")
    a_geocoder = {k: s for k, s in uniques.items()
                  if not s["hors_france"] and not s["sans_commune"] and not s["refus"] and s["voie"]}
    resultats = {k: None for k in uniques}

    # ---- Passe 1 : CSV "numero voie" + filtre INSEE (logique d'origine) ----
    journal(f"Passe 1 (CSV, numero + voie, filtre INSEE) : {len(a_geocoder)} adresses...")
    ids = {f"a{i}": k for i, k in enumerate(a_geocoder)}
    def req1(i, s):
        if s["insee"]:
            return {"id": i, "q": s["adresse_structuree"], "citycode": s["insee"]}
        return {"id": i, "q": f"{s['adresse_structuree']} {s['cp']} {s['commune']}".strip()}
    lot1 = [req1(i, a_geocoder[k]) for i, k in ids.items()]
    avec = [r for r in lot1 if r.get("citycode")]
    rep = geocoder_csv(avec, APIS[API]["csv"], "passe1", 0, len(lot1))
    rep.update(geocoder_csv([r for r in lot1 if not r.get("citycode")], APIS[API]["csv"], "passe1",
                            len(avec), len(lot1)))
    for i, k in ids.items():
        s = a_geocoder[k]
        resultats[k] = meilleur(s, [(rep.get(i, resultat_vide()), s["numero"], s["voie"], "1-CSV")])
    restants = [k for k in a_geocoder if not est_final(resultats[k])]
    journal(f"  -> {len(a_geocoder) - len(restants)} fiables a l'adresse, {len(restants)} a relancer.")
    AVANCEMENT.bilan(len(restants), len(a_geocoder) - len(restants))

    # ---- Passe 2 : variantes en CSV ----
    reqs, meta = [], {}
    for k in restants:
        for j, (q, ins, n, v, nom) in enumerate(variantes(a_geocoder[k])):
            rid = f"{len(reqs)}"
            reqs.append({"id": rid, "q": q, "citycode": ins or ""})
            meta[rid] = (k, n, v, f"2-{nom}")
    journal(f"Passe 2 (CSV, variantes) : {len(reqs)} requetes pour {len(restants)} adresses...")
    AVANCEMENT.maj("passe2", 0, len(reqs), force=True)
    sans_filtre = [r for r in reqs if not r["citycode"]]
    avec_filtre = [r for r in reqs if r["citycode"]]
    rep = {}
    rep.update(geocoder_csv(avec_filtre, APIS[API]["csv"], "passe2", 0, len(reqs)))
    rep.update(geocoder_csv(sans_filtre, APIS[API]["csv"], "passe2", len(avec_filtre), len(reqs)))
    for rid, (k, n, v, passe) in meta.items():
        s = a_geocoder[k]
        cand = [(rep.get(rid, resultat_vide()), n, v, passe)]
        if resultats[k]:
            cand.append((resultats[k][1], s["numero"], s["voie"], resultats[k][2]))
        resultats[k] = meilleur(s, cand) or resultats[k]
    restants = [k for k in a_geocoder if not est_final(resultats[k])]
    journal(f"  -> reste {len(restants)} adresses non fiables a l'adresse.")
    AVANCEMENT.bilan(len(restants), len(a_geocoder) - len(restants))
    AVANCEMENT.prevoir("passe3", len(restants))

    # ---- Passe 3 : JSON multi-candidats ----
    journal(f"Passe 3 (JSON, 10 candidats, housenumber puis voie / lieu-dit) : {len(restants)} adresses...")

    def passe3(k):
        s = a_geocoder[k]
        sfx = "" if s["insee"] else f" {s['cp']} {s['commune']}"
        cand = []
        if resultats[k]:
            cand.append((resultats[k][1], s["numero"], s["voie"], resultats[k][2]))
        qs = [(s["adresse_structuree"], s["numero"], s["voie"])] + \
             [(f"{(a[0] or s['numero'])} {a[1]}".strip(), a[0] or s["numero"], a[1]) for a in s["alternatives"][:2]]
        for q, n, v in qs:
            if n:
                for r in geocoder_json(q + sfx, s["insee"] or None, "housenumber", 10, tous=True):
                    cand.append((r, n, v, "3-JSON housenumber"))
            b = meilleur(s, cand)
            if est_final(b):
                return k, b
            for r in geocoder_json(v + sfx, s["insee"] or None, "street", 5, tous=True):
                cand.append((r, n, v, "3-JSON voie"))
            for r in geocoder_json(v + sfx, s["insee"] or None, "locality", 3, tous=True):
                cand.append((r, n, v, "3-JSON lieu-dit"))
        if s["lieu_dit"]:
            for r in geocoder_json(s["lieu_dit"] + sfx, s["insee"] or None, "locality", 3, tous=True):
                cand.append((r, "", s["lieu_dit"], "3-JSON lieu-dit (ligne 4)"))
        return k, meilleur(s, cand)

    with ThreadPoolExecutor(NB_THREADS) as ex:
        # ordre d'achevement (et non d'envoi) : le compteur avance sans a-coups
        for no, fut in enumerate(as_completed([ex.submit(passe3, k) for k in restants]), 1):
            k, b = fut.result()
            resultats[k] = b
            AVANCEMENT.maj("passe3", no, len(restants))
            if no % 1000 == 0:
                journal(f"  {no}/{len(restants)}")

    non_trouvees = sum(1 for k in uniques if not est_final(resultats[k]))
    AVANCEMENT.bilan(non_trouvees, len(uniques) - non_trouvees)

    # ---- Type de voie errone : "PLACE DE LA VICTOIRE" -> "6 Rue de la Victoire" ----
    # Accepte seulement si la voie du fichier n'existe pas dans la commune et
    # qu'une seule voie porte ce nom (Rue, Place, Allee... confondus).
    a_corriger = [k for k in a_geocoder if resultats[k] and resultats[k][0][2] == "a verifier"
                  and resultats[k][0][3].startswith("type de voie different") and not a_geocoder[k].get("alertes")]
    journal(f"Controle des types de voie errones : {len(a_corriger)} adresses.")

    def corriger_type(k):
        s = a_geocoder[k]
        (rang, prec, fiab, motif, sim), r, passe = resultats[k]
        nom = nom_sans_type(s["voie"])
        if len(nom.replace(" ", "")) < 4 or nom != nom_sans_type(r.get("voie")) or not s["insee"]:
            return k, None
        rues = [x for x in geocoder_json(s["voie"], s["insee"], "street", 10, tous=True, autocomplete=1)
                if x.get("type") == "street"]
        rues += [x for x in geocoder_json(nom, s["insee"], "street", 10, tous=True, autocomplete=1)
                 if x.get("type") == "street"]
        if s["cp"]:
            # Communes fusionnees (Dunkerque...) : le code postal designe l'ancienne commune.
            if r.get("postcode") != s["cp"]:
                return k, None
            rues = [x for x in rues if x.get("postcode") == s["cp"]]
        if any(similarite(s["voie"], x.get("voie")) >= SEUIL_SIMILARITE_VOIE for x in rues):
            return k, None  # la voie du fichier existe : le numero est ailleurs
        homonymes = {norm(x.get("voie")) for x in rues if nom_sans_type(x.get("voie")) == nom}
        if homonymes != {norm(r.get("voie"))}:
            return k, None
        motif = (f"type de voie corrige ({s['voie']} -> {r.get('voie')}) : seule voie de ce nom "
                 f"dans la commune, numero present")
        return k, ((rang, prec, "fiable", motif, sim), r, passe)

    AVANCEMENT.maj("types", 0, len(a_corriger), force=True)
    with ThreadPoolExecutor(NB_THREADS) as ex:
        for no, fut in enumerate(as_completed([ex.submit(corriger_type, k) for k in a_corriger]), 1):
            k, b = fut.result()
            AVANCEMENT.maj("types", no, len(a_corriger))
            if b:
                resultats[k] = b

    # ---- Passe 4 : commune ----
    communes = {}
    manquants = [k for k, s in uniques.items() if resultats[k] is None and not s["hors_france"]
                 and not s["sans_commune"] and not s["refus"]]
    journal(f"Passe 4 (centre de commune) : {len(manquants)} adresses.")
    for no, k in enumerate(manquants, 1):
        AVANCEMENT.maj("passe4", no, len(manquants))
        s = uniques[k]
        cle_c = s["insee"] or norm(s["commune"])
        if cle_c not in communes:
            r = geocoder_json(s["commune"] or s["insee"], s["insee"] or None, "municipality", 1)
            if r.get("type") is None and s["insee"]:
                nom = insee_existe(s["insee"])[1]
                r = geocoder_json(nom or s["insee"], s["insee"], "municipality", 1)
            if r.get("type") is None and not s["insee"] and re.fullmatch(r"\d{5}", s["cp"]):
                r = geocoder_json(s["commune"] or s["cp"], None, "municipality", 1, postcode=s["cp"])
            communes[cle_c] = r
        r = communes[cle_c]
        resultats[k] = meilleur(s, [(r, "", "", "4-commune")])

    # ---- Passe 5 : commune du fichier erronee -> commune voisine ----
    # Ex. la colonne commune contient la commune du service et non celle du
    # domicile : on cherche la meme adresse autour de la commune (rayon limite).
    voisins = [k for k, s in a_geocoder.items() if s["numero"] and resultats[k]
               and resultats[k][0][1] == "municipality"]
    journal(f"Passe 5 (meme adresse dans une commune voisine, {RAYON_VOISIN_KM} km) : {len(voisins)} adresses.")

    def passe5(k):
        s = a_geocoder[k]
        c = resultats[k][1]
        if c.get("lat") is None:
            return k, None
        trouve = None
        for type_ in ("housenumber", "street"):
            for r in geocoder_json(s["adresse_structuree"], None, type_, 10, tous=True, lat=c["lat"], lon=c["lon"]):
                if r.get("lat") is None:
                    continue
                d = distance_km(c["lat"], c["lon"], r["lat"], r["lon"])
                sim = similarite(s["voie"], r.get("voie"))
                num_ok = type_ == "street" or numero_base(s["numero"]) == numero_base(r.get("numero"))
                if d <= RAYON_VOISIN_KM and sim >= SEUIL_SIMILARITE_VOIE and num_ok and \
                        (trouve is None or d < trouve[0]):
                    trouve = (d, r, sim)
            if trouve:
                d, r, sim = trouve
                motif = (f"adresse trouvee a {r.get('city')} ({d:.1f} km), "
                         f"pas a {s['commune'] or s['insee']} comme indique dans le fichier")
                if s.get("alertes"):
                    motif += " ; " + " ; ".join(s["alertes"])
                return k, ((45 if type_ == "housenumber" else 35, type_, "a verifier", motif, sim), r, "5-commune voisine")
        return k, None

    with ThreadPoolExecutor(NB_THREADS) as ex:
        for no, fut in enumerate(as_completed([ex.submit(passe5, k) for k in voisins]), 1):
            k, b = fut.result()
            AVANCEMENT.maj("passe5", no, len(voisins))
            if b:
                resultats[k] = b

    # ---- Passe 6 : reprise par IA (optionnelle) ----
    infos_ia = passe_ia(uniques, resultats) if REPRISE_IA else {}

    # ---- Voies BAN proches, pour l'agent IA qui reprendra l'Excel "a reprendre" ----
    voies_reprise = {}
    if VOIES_REPRISE_MAX > 0:
        cibles = [k for k, s in uniques.items() if a_reprendre_ia(s, resultats[k])][:VOIES_REPRISE_MAX]
        journal(f"Voies BAN proches pour la reprise : {len(cibles)} adresses...")
        with ThreadPoolExecutor(NB_THREADS) as ex:
            for no, (k, v) in enumerate(zip(cibles, ex.map(lambda k: voies_connues(uniques[k], 10), cibles)), 1):
                voies_reprise[k] = " ; ".join(v)
                AVANCEMENT.maj("voies", no, len(cibles))

    # ---- Restitution ----
    journal("Restitution...")
    AVANCEMENT.maj("restitution", 0, len(df), force=True)
    # Departements "normaux" du fichier (>= 10 % des lignes) : un resultat
    # ailleurs est signale (Paris, Pas-de-Calais, Corse... dans un fichier du Nord).
    deps = Counter(s["insee"][:2] for s in struct if s["insee"])
    total_dep = sum(deps.values())
    deps_fichier = {d for d, n in deps.items() if total_dep and n / total_dep >= 0.10}
    sorties = []
    for k, s in zip(cles, struct):
        b = resultats[k]
        ligne = {
            "adresse_initiale": " | ".join(txt(x) for x in [] if x),
            "adresse_structuree": s["adresse_structuree"],
            "numero_structure": s["numero"], "voie_structuree": s["voie"],
            "complement_adresse": s["complement"], "commune_deleguee_lieu_dit": s["lieu_dit"],
            "anomalies_structure": "; ".join(s["anomalies"]),
            "adresse_lue": " | ".join(s["lignes_brutes"]),
            "voies_ban_proches": voies_reprise.get(k, ""),
        }
        if REPRISE_IA:
            i = infos_ia.get(k, {})
            ligne.update({c: i.get(c, "") for c in COLONNES_IA})
        if b:
            (rang, precision, fiab, motif, sim), r, passe = b
            lon, lat = r.get("lon"), r.get("lat")
            if precision == "street" and r.get("type") == "housenumber":
                # Numero absent : on garde le resultat comme position "a la rue"
                # mais sans pretendre au numero.
                pass
            x, y = vers_lambert93(lon, lat)
            dep_r = (r.get("citycode") or "")[:2]
            hors_dep = bool(deps_fichier and dep_r and dep_r not in deps_fichier)
            if hors_dep:
                motif = f"{motif} ; hors departement(s) du fichier ({', '.join(sorted(deps_fichier))})"
            ligne.update({
                "hors_departement": "oui" if hors_dep else "",
                "adresse_geocodee": r.get("label"), "type_ban": r.get("type"),
                "score_ban": round(r.get("score") or 0, 3), "similarite_voie": sim,
                "qualite_geocodage": QUALITE[precision], "fiabilite": fiab, "motif": motif,
                "passe": passe, "code_insee_ban": r.get("citycode"), "id_ban": r.get("id"),
                "longitude_wgs84": lon, "latitude_wgs84": lat, "x_l93": x, "y_l93": y,
            })
        else:
            if s["refus"]:
                motif = "adresse inexploitable (idem, inconnue, SDF, '?'...)"
            elif s["sans_commune"]:
                motif = "ni commune, ni code postal, ni code INSEE : localisation impossible sans risque d'erreur"
            elif s["hors_france"]:
                motif = "adresse hors France : non couverte par la BAN"
            elif not s["insee"]:
                motif = "commune introuvable en France (sans code INSEE, probablement etrangere)"
            elif not s["voie"]:
                motif = "aucune voie exploitable"
            else:
                motif = "aucun resultat BAN coherent"
            ligne.update({"hors_departement": "", "adresse_geocodee": "", "type_ban": "", "score_ban": "", "similarite_voie": "",
                          "qualite_geocodage": QUALITE[None], "fiabilite": "", "motif": motif, "passe": "",
                          "code_insee_ban": "", "id_ban": "", "longitude_wgs84": "", "latitude_wgs84": "",
                          "x_l93": "", "y_l93": ""})
        sorties.append(ligne)
    res = pd.DataFrame(sorties, index=df.index)
    res["adresse_initiale"] = df[col_lignes].apply(
        lambda r: " | ".join(txt(x) for x in r if txt(x)), axis=1) + " " + \
        (df[col_cp] if col_cp else "") + " " + (df[col_commune] if col_commune else "")
    res["adresse_initiale"] = res["adresse_initiale"].str.strip()
    return df, res

# =============================================================================
# ECRITURE
# =============================================================================


def synthese(res):
    lignes = []
    total = max(len(res), 1)
    for q in ["à l'adresse", "à la rue", "au lieu-dit", "à la commune", "non localisé"]:
        sous = res[res["qualite_geocodage"] == q]
        f = (sous["fiabilite"] == "fiable").sum()
        lignes.append({"qualite_geocodage": q, "lignes": len(sous), "%": round(100 * len(sous) / total, 2),
                       "dont fiables": int(f), "dont a verifier": int(len(sous) - f) if q != "non localisé" else 0})
    return pd.DataFrame(lignes)


def neutraliser(df):
    """Anti-injection de formules a l'export CSV ('=...', '+...', '@...')."""
    return df.apply(lambda c: c.map(lambda v: "'" + v if isinstance(v, str) and v[:1] in ("=", "+", "@")
                                     or (isinstance(v, str) and v[:1] == "-" and not re.fullmatch(r"-?[\d.,]+", v))
                                     else v))


def nom_onglet(nom, pris):
    nom = re.sub(r"[\[\]:*?/\\]", " ", nom)[:31].strip() or "Feuille"
    base, k = nom, 2
    while nom.lower() in pris:
        nom = f"{base[:28]} {k}"
        k += 1
    pris.add(nom.lower())
    return nom


STATUTS = [("Réussi à l'adresse", "Réussis à l'adresse"), ("À la rue", "À la rue"),
           ("Commune / lieu-dit", "Commune - lieu-dit"), ("Corrigé par IA", "Corrigés par IA"),
           ("À vérifier", "À vérifier"), ("Non localisé", "Non localisés")]


def statut(res):
    """Statut de restitution d'une ligne (un seul par ligne)."""
    def un(q, f, p):
        if q == "non localisé":
            return "Non localisé"
        if p == "6-IA":
            return "Corrigé par IA"
        if f != "fiable":
            return "À vérifier"
        return {"à l'adresse": "Réussi à l'adresse", "à la rue": "À la rue"}.get(q, "Commune / lieu-dit")
    return [un(q, f, p) for q, f, p in zip(res["qualite_geocodage"], res["fiabilite"], res["passe"])]


def ouvrir_ecriture(chemin):
    """Si le fichier est deja ouvert dans Excel (verrouille), on ecrit a cote."""
    try:
        if chemin.exists():
            with chemin.open("a"):
                pass
        return chemin
    except PermissionError:
        autre = chemin.with_name(f"{chemin.stem}_{time.strftime('%Y%m%d_%H%M%S')}{chemin.suffix}")
        journal(f"  {chemin.name} est ouvert dans Excel : ecriture dans {autre.name}")
        return autre


def ecrire(traites, dossier):
    """traites : liste de (nom_onglet, df_origine, res).
    Un classeur Excel : Synthese, un onglet par statut (reussis, a la rue,
    commune, a verifier, non localises), puis le detail complet par onglet."""
    dossier.mkdir(parents=True, exist_ok=True)
    base = FICHIER_ENTREE.stem
    xlsx = ouvrir_ecriture(dossier / f"{base}_geocode.xlsx")
    csv_norme = ouvrir_ecriture(dossier / "result_geocodage.csv")
    for _, _, res in traites:
        res.insert(1, "statut", statut(res))
    tous = pd.concat([res.assign(onglet=f) for f, _, res in traites])
    cols_norme = ["adresse_initiale", "adresse_geocodee", "x_l93", "y_l93", "qualite_geocodage"]
    neutraliser(tous[cols_norme].rename(columns={"x_l93": "longitude_l93", "y_l93": "latitude_l93"})).to_csv(
        csv_norme, sep=";", index=False, encoding="utf-8-sig")
    total = max(len(tous), 1)
    par_statut = pd.DataFrame([{"statut": st, "lignes": int((tous["statut"] == st).sum()),
                                "%": round(100 * (tous["statut"] == st).sum() / total, 2),
                                "onglet du classeur": feuille} for st, feuille in STATUTS])
    syn = synthese(tous)
    par_onglet = []
    for f, _, res in traites:
        ligne = {"onglet": f, "lignes": len(res)}
        ligne.update({st: int((res["statut"] == st).sum()) for st, _ in STATUTS})
        ligne["% réussis à l'adresse"] = round(100 * ligne["Réussi à l'adresse"] / max(len(res), 1), 1)
        par_onglet.append(ligne)
    par_onglet = pd.DataFrame(par_onglet)
    motifs = tous.groupby(["statut", "motif"]).size().reset_index(name="lignes") \
        .sort_values("lignes", ascending=False)
    csvs = []
    try:
        import xlsxwriter  # noqa: F401
        moteur, opts = "xlsxwriter", {"engine_kwargs": {"options": {"strings_to_formulas": False,
                                                                   "strings_to_urls": False}}}
    except ImportError:
        moteur, opts = "openpyxl", {}
    pris = {"synthese", "_onglets"} | {f.lower() for _, f in STATUTS}
    complets, index_onglets = [], []
    for f, df, res in traites:
        # Les voies proches ne servent qu'a l'Excel "a reprendre".
        complet = pd.concat([df, res.drop(columns=["voies_ban_proches"], errors="ignore")], axis=1)
        complets.append((f, complet))
        nom_csv = ouvrir_ecriture(dossier / (f"{base}_geocode.csv" if len(traites) == 1 else
                                             f"{base}_{re.sub(r'[^A-Za-z0-9]+', '_', sans_accents(str(f))).strip('_')}_geocode.csv"))
        neutraliser(complet).to_csv(nom_csv, sep=";", index=False, encoding="utf-8-sig")
        csvs.append(nom_csv)
    with pd.ExcelWriter(xlsx, engine=moteur, **opts) as w:
        pd.DataFrame({"Fichier traite": [str(FICHIER_ENTREE)], "Date": [time.strftime("%d/%m/%Y %H:%M")],
                      "Lignes": [len(tous)]}).to_excel(w, sheet_name="Synthese", index=False)
        par_statut.to_excel(w, sheet_name="Synthese", index=False, startrow=3)
        ligne0 = 3 + len(par_statut) + 3
        par_onglet.to_excel(w, sheet_name="Synthese", index=False, startrow=ligne0)
        ligne0 += len(par_onglet) + 3
        syn.to_excel(w, sheet_name="Synthese", index=False, startrow=ligne0)
        ligne0 += len(syn) + 3
        motifs.to_excel(w, sheet_name="Synthese", index=False, startrow=ligne0)
        w.sheets["Synthese"].set_column(0, 0, 45) if moteur == "xlsxwriter" else None
        # Un onglet par statut (toutes les colonnes d'origine + resultats).
        for st, feuille in STATUTS:
            parts = [c[c["statut"] == st].assign(onglet_source=f) for f, c in complets]
            sous = pd.concat(parts) if parts else pd.DataFrame()
            if len(complets) > 1:
                # Plusieurs onglets aux colonnes differentes : resultats d'abord,
                # puis les colonnes d'origine (union de tous les onglets).
                cols_res = [c for c in traites[0][2].columns if c in sous.columns]
                sous = sous[["onglet_source"] + cols_res +
                            [c for c in sous.columns if c != "onglet_source" and c not in cols_res]]
            else:
                sous = sous.drop(columns=["onglet_source"])
            sous.to_excel(w, sheet_name=feuille, index=False)
        # Detail complet, onglet par onglet du fichier d'origine.
        for (f, complet), (_, df, _) in zip(complets, traites):
            feuille = nom_onglet("Tout - " + str(f), pris)
            complet.to_excel(w, sheet_name=feuille, index=False)
            index_onglets.append({"feuille": feuille, "onglet": str(f), "colonnes_origine": len(df.columns),
                                  "fichier": FICHIER_ENTREE.name})
        # Onglet technique masque : permet de reintegrer les corrections de l'agent IA.
        pd.DataFrame(index_onglets).to_excel(w, sheet_name="_onglets", index=False)
        if moteur == "xlsxwriter":
            w.sheets["_onglets"].hide()
        else:
            w.sheets["_onglets"].sheet_state = "hidden"
    reprise = ecrire_reprise(tous, ouvrir_ecriture(dossier / f"{base}_a_reprendre.xlsx"), moteur, opts)
    geojson = ecrire_geojson(complets, ouvrir_ecriture(dossier / f"{base}_geocode.geojson"))
    resume = {
        "fichier": FICHIER_ENTREE.name, "date": datetime.datetime.now().isoformat(timespec="seconds"),
        "lignes": int(len(tous)), "reprise_ia": REPRISE_IA, "qpv": bool(FICHIER_QPV),
        "par_statut": [{"statut": r["statut"], "lignes": int(r["lignes"]), "pourcentage": float(r["%"])}
                       for _, r in par_statut.iterrows()],
        "par_onglet": [{k: (int(v) if isinstance(v, (int, float)) and k != "% réussis à l'adresse" else
                            float(v) if k == "% réussis à l'adresse" else str(v)) for k, v in r.items()}
                       for _, r in par_onglet.iterrows()],
        "motifs": [{"statut": r["statut"], "motif": r["motif"], "lignes": int(r["lignes"])}
                   for _, r in motifs.head(30).iterrows()],
        "fichiers": {"excel": xlsx.name, "csv_norme": csv_norme.name, "geojson": geojson.name,
                     "csv": [c.name for c in csvs], "a_reprendre": reprise[0].name},
        "a_reprendre": {"lignes": reprise[1], "statuts": STATUTS_REPRISE},
    }
    if FICHIER_QPV and "qpv_situation" in tous.columns:
        resume["qpv_situation"] = {str(k): int(v) for k, v in tous["qpv_situation"].value_counts().items() if k}
    # Lignes a relire dans la web part : corrections IA et "a verifier" (adresse seulement,
    # pas les autres colonnes du fichier).
    cols_revue = [c for c in ["onglet", "ligne_excel", "statut", "adresse_initiale", "adresse_geocodee", "motif",
                              "decision_ia", "proposition_ia", "viabilite_ia", "explication_ia",
                              "proposition_ia_2", "viabilite_ia_2", "proposition_ia_3", "viabilite_ia_3",
                              "longitude_wgs84", "latitude_wgs84"] if c in tous.columns]
    revue = tous[tous["statut"].isin(["Corrigé par IA", "À vérifier", "Non localisé"])][cols_revue]
    if "viabilite_ia" in revue.columns:   # les propositions IA les plus solides d'abord
        revue = revue.assign(_v=pd.to_numeric(revue["viabilite_ia"], errors="coerce").fillna(-1)) \
                     .sort_values("_v", ascending=False, kind="stable").drop(columns="_v")
    revue = revue.head(500)
    if REPRISE_IA and "decision_ia" in tous.columns:
        d = tous["decision_ia"].fillna("").astype(str)
        resume["ia"] = {"seuil_appliquee": SEUIL_IA_APPLIQUEE, "seuil_suggestion": SEUIL_IA_SUGGESTION,
                        "appliquees": int(d.str.startswith("appliquee").sum()),
                        "suggestions": int(d.str.startswith(("suggestion", "ambigue")).sum()),
                        "confirmations": int(d.str.startswith("confirme").sum()),
                        "sans_proposition": int(d.str.startswith(("aucune", "adresse jugee")).sum()),
                        "indisponible": int(d.str.startswith("IA indisponible").sum())}
    resume["a_relire"] = json.loads(revue.to_json(orient="records", force_ascii=False))
    (dossier / "synthese.json").write_text(json.dumps(resume, ensure_ascii=False, indent=1), encoding="utf-8")
    return xlsx, csvs, csv_norme, par_statut, par_onglet


COLONNES_AGENT = ["ia_decision", "ia_numero", "ia_voie", "ia_lieu_dit", "ia_complement", "ia_code_postal",
                  "ia_commune", "ia_confiance", "ia_explication",
                  "ia2_numero", "ia2_voie", "ia2_lieu_dit", "ia2_complement", "ia2_code_postal", "ia2_commune",
                  "ia2_confiance", "ia2_explication", "validation_agent"]
COLONNES_REPRISE = ["onglet", "ligne_excel", "statut", "adresse_initiale", "adresse_lue", "code_postal_utilise",
                    "code_insee_utilise", "commune_utilisee", "numero_structure", "voie_structuree",
                    "commune_deleguee_lieu_dit", "complement_adresse", "adresse_geocodee", "qualite_geocodage",
                    "score_ban", "motif", "voies_ban_proches"]
LISEZ_MOI = [
    ("A reprendre", "Une ligne par adresse du fichier d'origine au statut final : " + ", ".join(STATUTS_REPRISE)
     + ". Seuls les champs d'adresse figurent ici (aucune autre donnee du fichier)."),
    ("Colonnes A a Q", "Lecture seule : ce que le geocodage a lu et trouve. Ne pas modifier onglet, "
     "ligne_excel ni adresse_initiale (elles servent a remettre la correction sur la bonne ligne)."),
    ("voies_ban_proches", "Voies et lieux-dits de la BAN dans la commune, les plus ressemblants a la saisie. "
     "Reprendre de preference un de ces libelles a l'identique."),
    ("ia_decision", "'exploitable' si une proposition est faite, 'inexploitable' sinon (adresse vide, "
     "inconnue, SDF, hors France, sans voie ni lieu identifiable)."),
    ("ia_numero ... ia_commune", "Proposition principale. Ne jamais inventer un numero absent de l'adresse "
     "d'origine. Laisser ia_code_postal / ia_commune vides si inchanges."),
    ("ia_confiance", "Entier de 0 a 100 : probabilite que la proposition designe le lieu voulu."),
    ("ia2_...", "Seconde proposition, seulement si elle est reellement plausible."),
    ("validation_agent", "Facultatif, rempli par une personne : 'oui' force l'application si la BAN trouve "
     "l'adresse, 'non' l'ecarte. Vide : regle des seuils."),
    ("Reintegration", f"Chaque proposition est renvoyee a la BAN puis notee (taux de viabilite). Appliquee "
     f"si >= {SEUIL_IA_APPLIQUEE} %, suggestion si >= {SEUIL_IA_SUGGESTION} %, ambigue si deux propositions "
     f"a moins de {ECART_IA_AMBIGU} points. Les coordonnees ne viennent jamais de ce fichier."),
]


def ecrire_reprise(tous, chemin, moteur="openpyxl", opts=None):
    """Excel des adresses a reprendre par l'agent IA (statuts finaux non reussis).
    Retour (chemin, nombre de lignes)."""
    sous = tous[tous["statut"].isin(STATUTS_REPRISE)].copy()
    for c in COLONNES_REPRISE:
        if c not in sous.columns:
            sous[c] = ""
    ordre = {s: i for i, s in enumerate(STATUTS_REPRISE)}
    sous = sous.assign(_o=sous["statut"].map(ordre)).sort_values(["_o", "onglet", "ligne_excel"], kind="stable")
    sous = sous[COLONNES_REPRISE].reset_index(drop=True)
    for c in COLONNES_AGENT:
        sous[c] = ""
    with pd.ExcelWriter(chemin, engine=moteur, **(opts or {})) as w:
        neutraliser(sous).to_excel(w, sheet_name="A reprendre", index=False)
        pd.DataFrame(LISEZ_MOI, columns=["element", "explication"]).to_excel(w, sheet_name="Lisez-moi", index=False)
        if moteur == "xlsxwriter":
            ws = w.sheets["A reprendre"]
            ws.freeze_panes(1, 4)
            ws.autofilter(0, 0, len(sous), len(sous.columns) - 1)
            ws.set_column(0, len(COLONNES_REPRISE) - 1, 18)
            ws.set_column(len(COLONNES_REPRISE), len(sous.columns) - 1, 16,
                          w.book.add_format({"bg_color": "#FFF7D6"}))
            w.sheets["Lisez-moi"].set_column(0, 0, 26)
            w.sheets["Lisez-moi"].set_column(1, 1, 120)
    return chemin, int(len(sous))


def ecrire_geojson(complets, chemin):
    """Points WGS84 (EPSG:4326, norme GeoJSON) avec toutes les colonnes, pour le SIG
    (ArcGIS : outil "JSON vers entites" / ajout direct dans ArcGIS Online ; QGIS : glisser-deposer).
    Les lignes non localisees sont exclues."""
    entites = []
    for f, complet in complets:
        for _, r in complet.iterrows():
            try:
                lon, lat = float(r["longitude_wgs84"]), float(r["latitude_wgs84"])
            except (TypeError, ValueError, KeyError):
                continue
            props = {"onglet_source": str(f)}
            for c, v in r.items():
                if c in ("longitude_wgs84", "latitude_wgs84"):
                    continue
                if v is None or (isinstance(v, float) and math.isnan(v)):
                    v = None
                elif hasattr(v, "item"):
                    v = v.item()
                elif not isinstance(v, (int, float, bool, str)):
                    v = str(v)
                props[str(c)] = v
            entites.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": [lon, lat]},
                            "properties": props})
    chemin.write_text(json.dumps({"type": "FeatureCollection", "features": entites}, ensure_ascii=False),
                      encoding="utf-8")
    return chemin


# =============================================================================
# REINTEGRATION DES CORRECTIONS DE L'AGENT IA (Excel "a reprendre" complete)
# =============================================================================
# L'agent IA (Copilot Studio...) remplit les colonnes ia_* de l'Excel "a reprendre".
# Rien n'est pris tel quel : chaque proposition est renvoyee a la BAN, notee
# (taux de viabilite), puis appliquee ou laissee en suggestion selon les seuils.
# L'Excel de base (onglets par statut, synthese, CSV, GeoJSON) est regenere.

RANG_QUALITE = {"non localisé": 0, "à la commune": 1, "au lieu-dit": 2, "à la rue": 3, "à l'adresse": 4}


def _cellule(v):
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return txt(v)


def lire_base(fichier_base):
    """Classeur produit par le moteur -> (nom du fichier source, [(onglet, df_origine, res)])."""
    classeur = pd.read_excel(fichier_base, sheet_name=None, dtype=object, keep_default_na=False)
    index = classeur.get("_onglets")
    if index is not None and len(index):
        lignes = [(txt(r["feuille"]), txt(r["onglet"]), int(r["colonnes_origine"]), txt(r.get("fichier")))
                  for _, r in index.iterrows()]
    else:   # classeur plus ancien : on retrouve la limite par la colonne ligne_excel
        lignes = []
        for feuille, d in classeur.items():
            if feuille.startswith("Tout - "):
                cols = list(d.columns)
                n = next((i for i in range(len(cols) - 1) if cols[i] == "ligne_excel" and cols[i + 1] == "statut"),
                         None)
                if n is not None:
                    lignes.append((feuille, feuille[7:], n, ""))
    if not lignes:
        raise ValueError("Ce classeur n'est pas un resultat du geocodage (onglets 'Tout - ...' introuvables).")
    traites, fichier = [], ""
    for feuille, onglet, n, nom in lignes:
        complet = classeur[feuille]
        df, res = complet.iloc[:, :n].copy(), complet.iloc[:, n:].copy()
        # pandas renomme "x" en "x.1" si le fichier d'origine avait deja une colonne "x"
        res.columns = [re.sub(r"\.\d+$", "", str(c)) for c in res.columns]
        res = res.drop(columns=["statut"], errors="ignore")
        traites.append((onglet, df, res))
        fichier = fichier or nom
    if not fichier:
        syn = classeur.get("Synthese")
        fichier = Path(txt(syn.iloc[0, 0])).name if syn is not None and len(syn) else ""
    return fichier, traites


def lire_reprise(fichier_reprise):
    """Excel 'a reprendre' complete -> {(onglet, ligne_excel): ligne}."""
    classeur = pd.read_excel(fichier_reprise, sheet_name=None, dtype=object, keep_default_na=False)
    feuille = next((f for f in classeur if norm(f) == "A REPRENDRE"), next(iter(classeur)))
    d = classeur[feuille]
    d.columns = [txt(c).strip().lower() for c in d.columns]
    manque = {"onglet", "ligne_excel", "ia_voie"} - set(d.columns)
    if manque:
        raise ValueError(f"Excel de reprise invalide : colonnes manquantes {', '.join(sorted(manque))}.")
    lignes = {}
    for _, r in d.iterrows():
        ligne = {c: _cellule(v) for c, v in r.items()}
        lignes[(ligne["onglet"], ligne["ligne_excel"])] = ligne
    return lignes


def propositions_agent(ligne):
    """Colonnes ia_* / ia2_* / ia3_* -> correction au format de l'IA."""
    props = []
    for pre in ("ia", "ia2", "ia3"):
        p = {k: ligne.get(f"{pre}_{k}", "") for k in
             ("numero", "voie", "lieu_dit", "complement", "code_postal", "commune", "confiance", "explication")}
        if not (p["voie"] or p["lieu_dit"]):
            continue
        try:
            p["confiance"] = max(0, min(100, int(round(float(str(p["confiance"]).replace("%", "").replace(",", "."))))))
        except ValueError:
            p["confiance"] = {"HAUTE": 90, "MOYENNE": 65, "BASSE": 40}.get(norm(p["confiance"]), 50)
        props.append(p)
    decision = norm(ligne.get("ia_decision", ""))
    exploitable = bool(props) and not decision.startswith("INEXPLOITABLE")
    return {"exploitable": exploitable, "explication": ligne.get("ia_explication", ""), "propositions": props,
            "inexploitable": decision.startswith("INEXPLOITABLE")}


def reintegrer(fichier_base, fichier_reprise, dossier, referentiel_qpv=None):
    """Applique l'Excel 'a reprendre' complete a l'Excel de base et regenere les resultats."""
    global FICHIER_ENTREE, REPRISE_IA
    nom_source, traites = lire_base(fichier_base)
    FICHIER_ENTREE = Path(nom_source or re.sub(r"_geocode$", "", Path(fichier_base).stem) + ".xlsx")
    reprise = lire_reprise(fichier_reprise)
    avant = Counter()
    for _, _, res in traites:
        avant.update(statut(res))
    a_traiter, voies, non_retrouvees = [], {}, 0
    index = {}
    for n, (onglet, df, res) in enumerate(traites):
        for c in COLONNES_IA + ["voies_ban_proches"]:
            if c not in res.columns:
                res[c] = ""
        res = res.astype(object)        # colonnes texte vides : pandas 3 les type "str"
        traites[n] = (onglet, df, res)
        for i, le in zip(res.index, res["ligne_excel"]):
            index[(onglet, _cellule(le))] = (n, i)
    for cle, ligne in reprise.items():
        if cle not in index:
            non_retrouvees += 1
            continue
        n, i = index[cle]
        res = traites[n][2]
        if ligne.get("adresse_initiale") and norm(ligne["adresse_initiale"]) != norm(_cellule(res.at[i, "adresse_initiale"])):
            non_retrouvees += 1      # ligne deplacee ou fichier d'un autre traitement : on ne touche a rien
            continue
        if ligne.get("voies_ban_proches"):
            voies[(n, i)] = ligne["voies_ban_proches"]
        c = propositions_agent(ligne)
        if c["propositions"] or c["inexploitable"] or ligne.get("validation_agent"):
            a_traiter.append((n, i, ligne, c))
    journal(f"Reintegration : {len(reprise)} lignes dans l'Excel de reprise, {len(a_traiter)} avec une "
            f"proposition de l'agent, {non_retrouvees} non retrouvees dans l'Excel de base.")

    def evaluer_ligne(item):
        n, i, ligne, c = item
        res = traites[n][2]
        lignes_adresse = [x.strip() for x in _cellule(res.at[i, "adresse_lue"]).split(" | ")] \
            if "adresse_lue" in res.columns and _cellule(res.at[i, "adresse_lue"]) else \
            [x.strip() for x in _cellule(res.at[i, "adresse_initiale"]).split(" | ")]
        s = structurer(lignes_adresse, _cellule(res.at[i, "code_postal_utilise"]),
                       _cellule(res.at[i, "code_insee_utilise"]), _cellule(res.at[i, "commune_utilisee"]))
        return item, noter_propositions(s, c["propositions"]) if c["exploitable"] else []

    nb = Counter()
    AVANCEMENT.phase("Réintégration : contrôle BAN des propositions de l'agent", 5, 0, len(a_traiter))
    with ThreadPoolExecutor(NB_THREADS) as ex:
        for no, ((n, i, ligne, c), notees) in enumerate(ex.map(evaluer_ligne, a_traiter), 1):
            res = traites[n][2]
            q_ancien = _cellule(res.at[i, "qualite_geocodage"])
            id_ancien = _cellule(res.at[i, "id_ban"])
            cat, texte, b = decider(
                c["exploitable"], c["explication"], notees,
                plus_precis=lambda b: RANG_QUALITE[QUALITE[b[0][1]]] >= RANG_QUALITE.get(q_ancien, 0),
                deja_trouve=lambda b: bool(id_ancien and b[1].get("id") == id_ancien),
                validation=ligne.get("validation_agent", ""))
            for col, val in {**{c2: "" for c2 in COLONNES_IA}, **colonnes_propositions(notees),
                             "decision_ia": texte}.items():
                res.at[i, col] = val
            nb[cat] += 1
            if b:
                v, prop, _, note = notees[0]
                (rang, prec, fiab, motif, sim), r, _ = b
                lon, lat = r.get("lon"), r.get("lat")
                x, y = vers_lambert93(lon, lat)
                maj = {"hors_departement": "", "adresse_geocodee": r.get("label"), "type_ban": r.get("type"),
                       "score_ban": round(r.get("score") or 0, 3), "similarite_voie": sim,
                       "qualite_geocodage": QUALITE[prec], "fiabilite": "a verifier",
                       "motif": motif_ia(v, prop, b, note, "l'agent IA"), "passe": "6-IA",
                       "code_insee_ban": r.get("citycode"), "id_ban": r.get("id"),
                       "longitude_wgs84": lon, "latitude_wgs84": lat, "x_l93": x, "y_l93": y}
                for col, val in maj.items():
                    if col in res.columns:
                        res.at[i, col] = val
            AVANCEMENT.phase("Réintégration : contrôle BAN des propositions de l'agent",
                             5 + 85 * no / max(len(a_traiter), 1), no, len(a_traiter), force=False)
    for (n, i), v in voies.items():
        traites[n][2].at[i, "voies_ban_proches"] = v
    if referentiel_qpv is not None:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import qpv  # noqa: E402
        for _, _, res in traites:
            qpv.enrichir(res, referentiel_qpv, RAYON_QPV)
    journal(f"  -> {nb['appliquee']} appliquees, {nb['suggestion']} suggestions, {nb['confirme']} confirmations, "
            f"{nb['refusee']} refusees par l'agent, {nb['aucune']} sans proposition viable, "
            f"{nb['inexploitable']} inexploitables.")
    REPRISE_IA = True
    AVANCEMENT.phase("Mise à jour de l'Excel de base et des statistiques", 92)
    sortie = ecrire(traites, Path(dossier))
    apres = Counter()
    for _, _, res in traites:
        apres.update(res["statut"])
    syn_json = Path(dossier) / "synthese.json"
    resume = json.loads(syn_json.read_text(encoding="utf-8"))
    resume["reintegration"] = {
        "date": datetime.datetime.now().isoformat(timespec="seconds"),
        "fichier_reprise": Path(fichier_reprise).name, "lignes_reprise": len(reprise),
        "avec_proposition": len(a_traiter), "non_retrouvees": non_retrouvees,
        "appliquees": nb["appliquee"], "suggestions": nb["suggestion"], "confirmations": nb["confirme"],
        "refusees": nb["refusee"], "sans_proposition": nb["aucune"], "inexploitables": nb["inexploitable"],
        "avant": {st: int(avant.get(st, 0)) for st, _ in STATUTS},
        "apres": {st: int(apres.get(st, 0)) for st, _ in STATUTS}}
    syn_json.write_text(json.dumps(resume, ensure_ascii=False, indent=1), encoding="utf-8")
    return sortie, resume["reintegration"]

# =============================================================================
# MAIN
# =============================================================================


def onglets_a_traiter(tableaux):
    """Garde les onglets qui contiennent vraiment des adresses."""
    retenus = []
    for nom, brut in tableaux.items():
        if brut is None or brut.empty or not brut.map(lambda v: bool(txt(v))).any().any():
            journal(f"Onglet {nom!r} : vide, ignore.")
            continue
        ligne_entete, df = tableau_avec_entete(brut)
        if df.empty:
            journal(f"Onglet {nom!r} : aucune donnee, ignore.")
            continue
        journal(f"Onglet {nom!r} : en-tete ligne {ligne_entete + 1}, {len(df)} lignes.")
        try:
            detecter_colonnes(df.head(3000))
        except KeyError:
            journal(f"Onglet {nom!r} : aucune colonne d'adresse reconnue, ignore.")
            continue
        retenus.append((nom, df))
    if not retenus:
        raise ValueError("Aucun onglet ne contient d'adresses reconnaissables.")
    return retenus


def analyser(fichier, feuille, sortie):
    """Mode --analyse : onglets, colonnes detectees et apercu, sans geocodage.
    Sert a la web part pour faire verifier la structure avant le traitement."""
    tableaux = lire_tableau(fichier, feuille)
    onglets, ignores = [], []
    for nom, brut in tableaux.items():
        if brut is None or brut.empty or not brut.map(lambda v: bool(txt(v))).any().any():
            ignores.append({"onglet": str(nom), "raison": "vide"})
            continue
        ligne_entete, df = tableau_avec_entete(brut)
        if df.empty:
            ignores.append({"onglet": str(nom), "raison": "aucune donnee"})
            continue
        try:
            lignes, c_num, c_voie, c_cp, c_insee, c_com, c_complete, notes, c_secours = detecter_colonnes(df.head(3000))
        except KeyError as exc:
            ignores.append({"onglet": str(nom), "raison": f"aucune colonne d'adresse reconnue ({exc})",
                            "colonnes": [str(c) for c in df.columns]})
            continue
        adresse = list(lignes or []) or [c for c in (c_num, c_voie, c_complete) if c]
        utiles = [c for c in dict.fromkeys(adresse + [c_num, c_voie, c_complete, c_cp, c_insee, c_com]) if c]
        apercu = [{str(c): txt(df.at[i, c]) for c in utiles} for i in df.index[:5]]
        onglets.append({
            "onglet": str(nom), "ligne_entete": int(ligne_entete) + 1, "lignes": int(len(df)),
            "colonnes": [str(c) for c in df.columns],
            "detection": {"adresse": [str(c) for c in adresse], "code_postal": c_cp, "code_insee": c_insee,
                          "commune": c_com},
            "notes": notes, "apercu": apercu,
        })
    Path(sortie).write_text(json.dumps({"fichier": fichier.name, "onglets": onglets, "ignores": ignores},
                                       ensure_ascii=False, indent=1, default=str), encoding="utf-8")


def main():
    global FICHIER_ENTREE, API, FICHIER_JOURNAL, CACHE_JSON, REPRISE_IA, FICHIER_QPV
    global COLONNES_ADRESSE, COLONNE_CODE_POSTAL, COLONNE_CODE_INSEE, COLONNE_COMMUNE
    ap = argparse.ArgumentParser()
    ap.add_argument("fichier", nargs="?", default=str(FICHIER_ENTREE))
    ap.add_argument("--feuille", default=FEUILLE_ENTREE)
    ap.add_argument("--api", choices=list(APIS), default=API)
    ap.add_argument("--max", type=int, default=None, help="limiter aux N premieres lignes (test)")
    ap.add_argument("--sortie", default=None)
    ap.add_argument("--ia", action="store_true", help="passe 6 : reprise par IA des adresses non trouvees")
    ap.add_argument("--qpv", default=None, help="GeoJSON des contours QPV (croisement dans / a moins de 500 m)")
    ap.add_argument("--progression", default=None, help="fichier JSON d'avancement (suivi web)")
    ap.add_argument("--analyse", default=None, metavar="SORTIE.json",
                    help="detecter les colonnes, ecrire le JSON et s'arreter")
    ap.add_argument("--colonnes-adresse", nargs="+", default=None)
    ap.add_argument("--colonne-cp", default=None)
    ap.add_argument("--colonne-insee", default=None)
    ap.add_argument("--colonne-commune", default=None)
    ap.add_argument("--reintegrer", default=None, metavar="A_REPRENDRE.xlsx",
                    help="fichier = Excel de base (resultat) ; applique l'Excel 'a reprendre' complete par l'agent IA")
    # Dans un Notebook (ArcGIS Pro, Jupyter), on ignore les arguments du noyau.
    a = ap.parse_args([] if "ipykernel" in sys.modules else None)
    FICHIER_ENTREE = Path(a.fichier)
    if not FICHIER_ENTREE.exists():
        raise FileNotFoundError(f"Fichier introuvable : {FICHIER_ENTREE}\n"
                                f"Modifiez FICHIER_EXCEL en haut du script.")
    API = a.api
    if a.analyse:
        analyser(FICHIER_ENTREE, a.feuille, a.analyse)
        return
    if a.reintegrer:
        FICHIER_QPV = a.qpv or FICHIER_QPV
        dossier = Path(a.sortie) if a.sortie else FICHIER_ENTREE.resolve().parent
        dossier.mkdir(parents=True, exist_ok=True)
        FICHIER_JOURNAL = dossier / "traitement_geocodage.log"
        if a.progression:
            AVANCEMENT.fichier = Path(a.progression)
        ref = None
        if FICHIER_QPV:
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            import qpv  # noqa: E402
            ref = qpv.ReferentielQPV(FICHIER_QPV, vers_lambert93)
        (xlsx, *_), bilan = reintegrer(FICHIER_ENTREE, Path(a.reintegrer), dossier, ref)
        journal("Statuts avant -> apres : " + " ; ".join(
            f"{st} {bilan['avant'][st]} -> {bilan['apres'][st]}" for st, _ in STATUTS))
        journal(f"TRAITEMENT TERMINE : {xlsx}")
        AVANCEMENT.ecrire_fichier("termine", force=True, termine=True)
        return
    REPRISE_IA = REPRISE_IA or a.ia
    FICHIER_QPV = a.qpv or FICHIER_QPV
    COLONNES_ADRESSE = a.colonnes_adresse or COLONNES_ADRESSE
    COLONNE_CODE_POSTAL = a.colonne_cp or COLONNE_CODE_POSTAL
    COLONNE_CODE_INSEE = a.colonne_insee or COLONNE_CODE_INSEE
    COLONNE_COMMUNE = a.colonne_commune or COLONNE_COMMUNE
    if a.progression:
        AVANCEMENT.fichier = Path(a.progression)
        AVANCEMENT.ecrire_fichier("lecture du fichier", force=True)
    referentiel_qpv = None
    if FICHIER_QPV:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import qpv  # noqa: E402
        referentiel_qpv = qpv.ReferentielQPV(FICHIER_QPV, vers_lambert93)
    # Resultats : Documents\\Resultats_geocodage\\<nom du fichier>\\ (hors du dossier
    # des donnees source ; modifiable avec --sortie ou DOSSIER_RESULTATS).
    if a.sortie:
        dossier = Path(a.sortie)
    else:
        base = Path(DOSSIER_RESULTATS) if DOSSIER_RESULTATS else Path.home() / "Documents" / "Resultats_geocodage"
        dossier = base / FICHIER_ENTREE.stem
    dossier.mkdir(parents=True, exist_ok=True)
    FICHIER_JOURNAL = dossier / "traitement_geocodage.log"
    FICHIER_JOURNAL.write_text("", encoding="utf-8")
    cache_fichier = dossier / f"cache_{API}_json.json"
    if cache_fichier.exists():
        try:
            CACHE_JSON = json.loads(cache_fichier.read_text(encoding="utf-8"))
        except Exception:
            CACHE_JSON = {}

    t0 = time.time()
    journal(f"API : {API} ({APIS[API]['search']})")
    journal(f"Lecture de {FICHIER_ENTREE.name}...")
    tableaux = lire_tableau(FICHIER_ENTREE, a.feuille)
    traites = []
    onglets = onglets_a_traiter(tableaux)
    AVANCEMENT.debut(sum(min(len(df), a.max or len(df)) for _, df in onglets), len(onglets))
    AVANCEMENT.ia, AVANCEMENT.voies_max = REPRISE_IA, VOIES_REPRISE_MAX
    for feuille, df in onglets:
        journal(f"===== Onglet {feuille!r} ({len(df)} lignes) =====")
        if a.max:
            df = df.head(a.max)
        AVANCEMENT.onglet_debut(str(feuille), len(df))
        AVANCEMENT.maj("communes", 0, 1, force=True)
        w, cols, origine = preparer(df)
        w = resoudre_communes(w)
        _, res = traiter(w, cols, "_CP", "_INSEE", "_COMMUNE")
        # Adresse initiale lisible, a partir des colonnes d'origine.
        def initiale(i):
            t = " | ".join(txt(x) for x in df.loc[i, origine] if txt(x))
            for v in (w.at[i, "_CP"], w.at[i, "_COMMUNE"]):
                if txt(v) and norm(v) not in norm(t):
                    t += " " + txt(v)
            return t
        res["adresse_initiale"] = [initiale(i) for i in df.index]
        res["adresse_initiale"] = res["adresse_initiale"].str.replace(r"\s+", " ", regex=True).str.strip()
        res.insert(0, "ligne_excel", [i + 1 if isinstance(i, int) else i for i in df.index])
        res.insert(2, "code_postal_utilise", w["_CP"])
        res.insert(3, "code_insee_utilise", w["_INSEE"])
        res.insert(4, "commune_utilisee", w["_COMMUNE"])
        if referentiel_qpv:
            qpv.enrichir(res, referentiel_qpv, RAYON_QPV)
        traites.append((feuille, df, res))
        AVANCEMENT.maj("restitution", len(df), len(df), force=True)
        AVANCEMENT.onglet_fin()
        journal("Synthese de l'onglet :\n" + synthese(res).to_string(index=False))
        cache_fichier.write_text(json.dumps(CACHE_JSON, ensure_ascii=False), encoding="utf-8")
    journal("Ecriture des fichiers...")
    AVANCEMENT.phase("Écriture de l'Excel, des CSV et du GeoJSON", 100 - AVANCEMENT.PART_ECRITURE)
    xlsx, csvs, csv2, par_statut, par_onglet = ecrire(traites, dossier)
    journal("Synthese par onglet :\n" + par_onglet.to_string(index=False))
    journal("Synthese globale :\n" + par_statut.to_string(index=False))
    for c in csvs:
        journal(f"CSV complet : {c}")
    journal(f"CSV norme : {csv2}")
    journal(f"TRAITEMENT TERMINE en {time.time() - t0:.0f} s  (100 %)")
    AVANCEMENT.ecrire_fichier("termine", force=True, termine=True)
    print("\n" + "=" * 78)
    print("  RESULTAT (Excel) :")
    print(f"  {xlsx.resolve()}")
    print("  Onglets : Synthese | " + " | ".join(f for _, f in STATUTS) + " | Tout - <onglet>")
    print("=" * 78, flush=True)


if __name__ == "__main__":
    main()
