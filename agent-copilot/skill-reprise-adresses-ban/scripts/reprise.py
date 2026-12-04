# -*- coding: utf-8 -*-
"""Outil du skill « reprise-adresses-ban » (bac a sable Copilot, sans reseau).

Travaille sur l'Excel « a reprendre » produit par le geocodage BAN du CD59
(onglet « A reprendre »). Seules les colonnes ia_* sont ecrites ; les colonnes
de lecture (onglet, ligne_excel, adresse_initiale...) ne sont jamais modifiees.

  python reprise.py etat    FICHIER.xlsx
  python reprise.py lot     FICHIER.xlsx [--taille 40] [--statut "Non localisé"] [--tout]
  python reprise.py ecrire  FICHIER.xlsx CORRECTIONS.json [--sortie COMPLETE.xlsx]
  python reprise.py verifier FICHIER.xlsx

CORRECTIONS.json : {"corrections": [{"ligne": 12, "exploitable": true, "explication": "",
  "propositions": [{"numero": "305", "voie": "Rue Georges Guynemer", "lieu_dit": "",
  "complement": "", "code_postal": "", "commune": "", "confiance": 92,
  "explication": "faute de frappe"}]}]}
« ligne » = numero de ligne Excel de l'onglet « A reprendre » (2 = premiere ligne de donnees).
"""

import argparse
import json
import re
import sys
import unicodedata
from collections import Counter

from openpyxl import load_workbook

FEUILLE = "A reprendre"
LECTURE = ["onglet", "ligne_excel", "statut", "adresse_initiale", "adresse_lue", "code_postal_utilise",
           "code_insee_utilise", "commune_utilisee", "numero_structure", "voie_structuree",
           "commune_deleguee_lieu_dit", "complement_adresse", "adresse_geocodee", "qualite_geocodage",
           "score_ban", "motif", "voies_ban_proches"]
CHAMPS = ["numero", "voie", "lieu_dit", "complement", "code_postal", "commune", "confiance", "explication"]
AGENT = ["ia_decision"] + [f"ia_{c}" for c in CHAMPS] + [f"ia2_{c}" for c in CHAMPS] + ["validation_agent"]
OBLIGATOIRES = ["onglet", "ligne_excel", "adresse_initiale", "ia_voie"]


def txt(v):
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip()


def norm(v):
    s = unicodedata.normalize("NFKD", txt(v).upper())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"[^A-Z0-9]+", " ", s).strip()


def ouvrir(chemin):
    wb = load_workbook(chemin)
    if FEUILLE not in wb.sheetnames:
        raise SystemExit(f"Onglet « {FEUILLE} » introuvable : ce n'est pas l'Excel a reprendre du geocodage.")
    ws = wb[FEUILLE]
    entetes = {txt(c.value).lower(): c.column for c in ws[1] if txt(c.value)}
    manque = [c for c in OBLIGATOIRES if c not in entetes]
    if manque:
        raise SystemExit("Colonnes manquantes : " + ", ".join(manque))
    for c in AGENT:                       # fichier ancien : on ajoute les colonnes manquantes
        if c not in entetes:
            col = ws.max_column + 1
            ws.cell(1, col, c)
            entetes[c] = col
    return wb, ws, entetes


def valeur(ws, entetes, ligne, col):
    return txt(ws.cell(ligne, entetes[col]).value) if col in entetes else ""


def traitee(ws, entetes, ligne):
    return bool(valeur(ws, entetes, ligne, "ia_decision") or valeur(ws, entetes, ligne, "ia_voie")
                or valeur(ws, entetes, ligne, "ia_lieu_dit"))


def cmd_etat(a):
    _, ws, e = ouvrir(a.fichier)
    total, faites, par_statut = 0, 0, Counter()
    for l in range(2, ws.max_row + 1):
        if not valeur(ws, e, l, "adresse_initiale"):
            continue
        total += 1
        par_statut[valeur(ws, e, l, "statut")] += 1
        faites += traitee(ws, e, l)
    print(json.dumps({"lignes": total, "deja_traitees": faites, "restantes": total - faites,
                      "par_statut": par_statut}, ensure_ascii=False, indent=1))


def cmd_lot(a):
    _, ws, e = ouvrir(a.fichier)
    lot = []
    for l in range(2, ws.max_row + 1):
        if not valeur(ws, e, l, "adresse_initiale") or (traitee(ws, e, l) and not a.tout):
            continue
        if a.statut and norm(valeur(ws, e, l, "statut")) != norm(a.statut):
            continue
        lot.append({"ligne": l, "statut": valeur(ws, e, l, "statut"),
                    "lignes_adresse": [x for x in valeur(ws, e, l, "adresse_lue").split(" | ") if x]
                    or [valeur(ws, e, l, "adresse_initiale")],
                    "code_postal": valeur(ws, e, l, "code_postal_utilise"),
                    "commune": valeur(ws, e, l, "commune_utilisee"),
                    "resultat_actuel": " ; ".join(x for x in (valeur(ws, e, l, "adresse_geocodee"),
                                                             valeur(ws, e, l, "qualite_geocodage"),
                                                             valeur(ws, e, l, "motif")) if x),
                    "voies_ban": [x for x in valeur(ws, e, l, "voies_ban_proches").split(" ; ") if x]})
        if len(lot) >= a.taille:
            break
    print(json.dumps({"adresses": lot}, ensure_ascii=False))


def chiffres(texte):
    return set(re.findall(r"\d+", texte))


def nettoyer(prop, adresse_origine, alertes, ligne):
    p = {c: txt(prop.get(c)) for c in CHAMPS}
    if not (p["voie"] or p["lieu_dit"]):
        return None
    # Jamais de numero invente : il doit figurer dans l'adresse d'origine.
    num = re.match(r"\d+", p["numero"])
    if p["numero"] and (not num or num.group(0) not in chiffres(adresse_origine)):
        alertes.append(f"ligne {ligne} : numero {p['numero']!r} absent de l'adresse d'origine, supprime")
        p["numero"] = ""
    try:
        p["confiance"] = max(0, min(100, int(round(float(p["confiance"].replace("%", "").replace(",", "."))))))
    except ValueError:
        p["confiance"] = {"HAUTE": 90, "MOYENNE": 65, "BASSE": 40}.get(norm(p["confiance"]), 50)
    if p["code_postal"] and not re.fullmatch(r"\d{5}", p["code_postal"]):
        alertes.append(f"ligne {ligne} : code postal {p['code_postal']!r} invalide, supprime")
        p["code_postal"] = ""
    for c in ("voie", "lieu_dit", "complement", "commune", "explication"):
        p[c] = p[c].lstrip("=+@-")[:200]          # pas de formule Excel
    return p


def cmd_ecrire(a):
    wb, ws, e = ouvrir(a.fichier)
    with open(a.corrections, encoding="utf-8") as f:
        donnees = json.load(f)
    corrections = donnees.get("corrections", donnees) if isinstance(donnees, dict) else donnees
    alertes, nb = [], Counter()
    for c in corrections:
        l = int(c.get("ligne", 0))
        if l < 2 or l > ws.max_row or not valeur(ws, e, l, "adresse_initiale"):
            alertes.append(f"ligne {l} inconnue, ignoree")
            continue
        origine = " ".join([valeur(ws, e, l, "adresse_lue"), valeur(ws, e, l, "adresse_initiale")])
        props = [p for p in (nettoyer(x, origine, alertes, l) for x in (c.get("propositions") or [])[:2]) if p]
        props.sort(key=lambda p: -p["confiance"])
        if sum(p["confiance"] for p in props) > 100 and len(props) == 2:
            alertes.append(f"ligne {l} : confiances > 100 au total, ramenees proportionnellement")
            t = sum(p["confiance"] for p in props)
            for p in props:
                p["confiance"] = int(p["confiance"] * 100 / t)
        exploitable = bool(c.get("exploitable", True)) and bool(props)
        for col in AGENT[:-1]:
            ws.cell(l, e[col], None)
        ws.cell(l, e["ia_decision"], "exploitable" if exploitable else "inexploitable")
        if not exploitable and c.get("explication"):
            ws.cell(l, e["ia_explication"], txt(c["explication"]).lstrip("=+@-")[:200])
        for pre, p in zip(("ia", "ia2"), props if exploitable else []):
            for champ in CHAMPS:
                ws.cell(l, e[f"{pre}_{champ}"], p[champ] if p[champ] != "" else None)
        nb["exploitable" if exploitable else "inexploitable"] += 1
    sortie = a.sortie or a.fichier
    wb.save(sortie)
    print(json.dumps({"ecrites": sum(nb.values()), **nb, "alertes": alertes, "fichier": sortie},
                     ensure_ascii=False, indent=1))


def cmd_verifier(a):
    _, ws, e = ouvrir(a.fichier)
    erreurs, alertes, nb = [], [], Counter()
    vus = set()
    for l in range(2, ws.max_row + 1):
        if not valeur(ws, e, l, "adresse_initiale"):
            continue
        cle = (valeur(ws, e, l, "onglet"), valeur(ws, e, l, "ligne_excel"))
        if cle in vus:
            erreurs.append(f"ligne {l} : onglet/ligne_excel en double {cle}")
        vus.add(cle)
        d = norm(valeur(ws, e, l, "ia_decision"))
        a_prop = bool(valeur(ws, e, l, "ia_voie") or valeur(ws, e, l, "ia_lieu_dit"))
        if not d and not a_prop:
            nb["non traitees"] += 1
            continue
        if d.startswith("INEXPLOITABLE"):
            nb["inexploitables"] += 1
            if a_prop:
                alertes.append(f"ligne {l} : inexploitable mais une proposition est remplie (elle sera ignoree)")
            continue
        nb["avec proposition"] += 1
        for pre in ("ia", "ia2"):
            conf = valeur(ws, e, l, f"{pre}_confiance")
            if (valeur(ws, e, l, f"{pre}_voie") or valeur(ws, e, l, f"{pre}_lieu_dit")) and \
                    not re.fullmatch(r"\d{1,3}", conf or "x"):
                alertes.append(f"ligne {l} : {pre}_confiance absente ou invalide ({conf!r})")
            num = re.match(r"\d+", valeur(ws, e, l, f"{pre}_numero"))
            origine = valeur(ws, e, l, "adresse_lue") + " " + valeur(ws, e, l, "adresse_initiale")
            if num and num.group(0) not in chiffres(origine):
                erreurs.append(f"ligne {l} : {pre}_numero {num.group(0)} absent de l'adresse d'origine (invente)")
        v = norm(valeur(ws, e, l, "validation_agent"))
        if v and v not in ("OUI", "NON", "O", "N"):
            alertes.append(f"ligne {l} : validation_agent doit valoir oui, non ou rester vide")
    print(json.dumps({"conforme": not erreurs, "compteurs": nb, "erreurs": erreurs[:50],
                      "alertes": alertes[:50]}, ensure_ascii=False, indent=1))
    sys.exit(0 if not erreurs else 1)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("etat"); p.add_argument("fichier"); p.set_defaults(f=cmd_etat)
    p = sp.add_parser("lot"); p.add_argument("fichier"); p.add_argument("--taille", type=int, default=40)
    p.add_argument("--statut", default=""); p.add_argument("--tout", action="store_true"); p.set_defaults(f=cmd_lot)
    p = sp.add_parser("ecrire"); p.add_argument("fichier"); p.add_argument("corrections")
    p.add_argument("--sortie", default=None); p.set_defaults(f=cmd_ecrire)
    p = sp.add_parser("verifier"); p.add_argument("fichier"); p.set_defaults(f=cmd_verifier)
    a = ap.parse_args(argv)
    a.f(a)


if __name__ == "__main__":
    main()
