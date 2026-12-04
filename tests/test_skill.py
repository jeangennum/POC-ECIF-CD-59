# -*- coding: utf-8 -*-
"""Tests du skill Copilot « reprise-adresses-ban » (script du bac a sable) et de la chaine
moteur -> Excel a reprendre -> skill -> reintegration."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest

RACINE = Path(__file__).resolve().parents[1]
SKILL = RACINE / "agent-copilot" / "skill-reprise-adresses-ban"
SCRIPT = SKILL / "scripts" / "reprise.py"
EXEMPLE = SKILL / "assets" / "exemple_a_reprendre.xlsx"


def lancer(*args, ok=True):
    p = subprocess.run([sys.executable, "-I", str(SCRIPT), *map(str, args)], capture_output=True, text=True)
    if ok:
        assert p.returncode == 0, p.stdout + p.stderr
    return p, (json.loads(p.stdout) if p.stdout.strip().startswith("{") else None)


def test_skill_frontmatter_valide():
    texte = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    assert texte.startswith("---\n") and not texte.startswith("﻿")
    entete = texte.split("---")[1]
    lignes = dict(l.split(": ", 1) for l in entete.strip().splitlines())
    assert lignes["name"] == "reprise-adresses-ban"
    assert 20 < len(lignes["description"]) < 300
    for lien in ("references/regles.md", "references/appels_ban.md", "references/plan_de_test.md",
                 "assets/exemple_a_reprendre.xlsx", "scripts/reprise.py"):
        assert (SKILL / lien).exists() and lien in texte or lien == "scripts/reprise.py"


def test_connecteur_n_expose_que_les_appels_du_script():
    sw = json.loads((RACINE / "agent-copilot" / "connecteur-ban" / "ban-geocodage.swagger.json").read_text("utf-8"))
    assert sw["host"] == "data.geopf.fr" and list(sw["paths"]) == ["/search"]
    params = {p["name"] for p in sw["paths"]["/search"]["get"]["parameters"]}
    # meme jeu de parametres que geocoder_json() du moteur
    assert params == {"q", "citycode", "postcode", "type", "limit", "autocomplete", "lat", "lon"}


def test_lot_ecrire_verifier(tmp_path):
    f = tmp_path / "a_reprendre.xlsx"
    shutil.copy(EXEMPLE, f)
    _, etat = lancer("etat", f)
    assert etat["lignes"] == etat["restantes"] == 15
    _, lot = lancer("lot", f, "--statut", "Commune / lieu-dit", "--taille", "50")
    guy = next(a for a in lot["adresses"] if "305 Rue Guyemer" in a["lignes_adresse"])
    assert "Rue Georges Guynemer" in guy["voies_ban"] and guy["statut"] == "Commune / lieu-dit"
    pieges = [a["ligne"] for a in lot["adresses"] if "Ignore" in a["lignes_adresse"][0]]
    corrections = {"corrections": [
        {"ligne": guy["ligne"], "exploitable": True, "propositions": [
            {"numero": "305", "voie": "Rue Georges Guynemer", "confiance": 92, "explication": "faute de frappe"},
            {"numero": "999", "voie": "Rue de Waremme", "confiance": "8", "explication": "piste"}]},
        {"ligne": pieges[0], "exploitable": False, "explication": "texte qui n'est pas une adresse"},
        {"ligne": 999, "exploitable": True, "propositions": []}]}
    (tmp_path / "lot.json").write_text(json.dumps(corrections), encoding="utf-8")
    _, r = lancer("ecrire", f, tmp_path / "lot.json")
    assert r["exploitable"] == 1 and r["inexploitable"] == 1
    assert any("999" in a and "absent" in a for a in r["alertes"])         # numero invente supprime
    assert any("ligne 999 inconnue" in a for a in r["alertes"])
    d = pd.read_excel(f, sheet_name="A reprendre", dtype=str, keep_default_na=False)
    origine = pd.read_excel(EXEMPLE, sheet_name="A reprendre", dtype=str, keep_default_na=False)
    for c in ("onglet", "ligne_excel", "adresse_initiale", "voies_ban_proches"):   # lecture seule
        assert d[c].tolist() == origine[c].tolist()
    g = d.iloc[guy["ligne"] - 2]
    assert (g["ia_voie"], g["ia_numero"], g["ia_confiance"]) == ("Rue Georges Guynemer", "305", "92")
    assert g["ia2_numero"] == "" and g["ia2_voie"] == "Rue de Waremme" and g["validation_agent"] == ""
    assert "Lisez-moi" in pd.ExcelFile(f).sheet_names
    _, v = lancer("verifier", f)
    assert v["conforme"] and v["compteurs"]["avec proposition"] == 1
    _, etat = lancer("etat", f)
    assert etat["restantes"] == 13
    # un numero invente saisi a la main est bloque par la verification
    d.loc[guy["ligne"] - 2, "ia_numero"] = "77"
    d.to_excel(tmp_path / "triche.xlsx", sheet_name="A reprendre", index=False)
    p, v = lancer("verifier", tmp_path / "triche.xlsx", ok=False)
    assert p.returncode == 1 and not v["conforme"] and "invente" in v["erreurs"][0]


def test_refuse_un_autre_excel(tmp_path):
    pd.DataFrame({"a": [1]}).to_excel(tmp_path / "x.xlsx", index=False)
    p, _ = lancer("etat", tmp_path / "x.xlsx", ok=False)
    assert p.returncode != 0 and "A reprendre" in (p.stdout + p.stderr)


@pytest.mark.reseau
def test_chaine_complete_moteur_skill_reintegration(tmp_path):
    moteur = RACINE / "moteur" / "geocodage_ban.py"
    sortie = tmp_path / "res"
    p = subprocess.run([sys.executable, "-I", str(moteur), str(RACINE / "tests" / "donnees" / "adresses_test_reprise.xlsx"),
                        "--sortie", str(sortie)], capture_output=True, text=True)
    assert p.returncode == 0, p.stdout[-2000:] + p.stderr[-2000:]
    syn = json.loads((sortie / "synthese.json").read_text(encoding="utf-8"))
    reprise = sortie / syn["fichiers"]["a_reprendre"]
    _, lot = lancer("lot", reprise, "--taille", "100")
    corr = []
    for a in lot["adresses"]:
        texte = a["lignes_adresse"][0]
        if "Guyemer" in texte:
            corr.append({"ligne": a["ligne"], "exploitable": True, "propositions": [
                {"numero": "305", "voie": "Rue Georges Guynemer", "confiance": 92}]})
        elif "Lefèvre" in texte:
            corr.append({"ligne": a["ligne"], "exploitable": True, "propositions": [
                {"numero": "1", "voie": "Rue Georges Lefebvre", "confiance": 85}]})
        elif "Florentine" in texte:
            corr.append({"ligne": a["ligne"], "exploitable": True, "propositions": [
                {"lieu_dit": "ZAE La Florentine", "confiance": 70}]})
        else:
            corr.append({"ligne": a["ligne"], "exploitable": False, "explication": "test"})
    (tmp_path / "lot.json").write_text(json.dumps({"corrections": corr}), encoding="utf-8")
    complete = tmp_path / "complete.xlsx"
    lancer("ecrire", reprise, tmp_path / "lot.json", "--sortie", complete)
    assert lancer("verifier", complete)[1]["conforme"]
    p = subprocess.run([sys.executable, "-I", str(moteur), str(sortie / syn["fichiers"]["excel"]), "--reintegrer",
                        str(complete), "--sortie", str(tmp_path / "res2")], capture_output=True, text=True)
    assert p.returncode == 0, p.stdout[-2000:] + p.stderr[-2000:]
    bilan = json.loads((tmp_path / "res2" / "synthese.json").read_text(encoding="utf-8"))["reintegration"]
    assert bilan["appliquees"] >= 2 and bilan["non_retrouvees"] == 0
    assert bilan["apres"]["Corrigé par IA"] >= 2
    assert sum(bilan["avant"].values()) == sum(bilan["apres"].values()) == 20
