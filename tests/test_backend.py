# -*- coding: utf-8 -*-
import io
import json
import os
import sys
from pathlib import Path

import pandas as pd
import pytest

RACINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RACINE / "backend"))

import api  # noqa: E402
from traitements import Service, StockageLocal  # noqa: E402

ALICE, BOB = "alice@cd59.fr", "bob@cd59.fr"


def xlsx(df):
    b = io.BytesIO()
    df.to_excel(b, index=False)
    return b.getvalue()


FICHIER = xlsx(pd.concat([pd.DataFrame({
    "Adresse": ["2 Place du Général de Gaulle", "305 Rue Guyemer", "Inconnue"],
    "CP": ["59800", "59500", "59000"], "Ville": ["LILLE", "DOUAI", "LILLE"]})] * 3, ignore_index=True))


@pytest.fixture
def service(tmp_path):
    return Service(StockageLocal(tmp_path / "stock"))


def appel(service, methode, chemin, user=ALICE, corps=b"", nom="adresses.xlsx", options=None, file=None):
    en_tetes = {"X-Nom-Fichier": nom, "X-Options": json.dumps(options or {})}
    statut, _, donnees = api.traiter(service, methode, chemin, en_tetes, corps, user,
                                     (file if file is not None else []).append)
    return statut, (json.loads(donnees) if donnees and donnees[:1] == b"{" else donnees)


def test_refus_sans_utilisateur(service):
    assert appel(service, "GET", "/api/traitements", user="")[0] == 401


@pytest.mark.parametrize("nom,corps,attendu", [
    ("virus.exe", b"MZ...", "Format non pris en charge"),
    ("faux.xlsx", b"pas un zip", "ne correspond pas"),
    ("vide.xlsx", b"", "vide"),
])
def test_fichiers_refuses(service, nom, corps, attendu):
    statut, rep = appel(service, "POST", "/api/traitements", corps=corps, nom=nom)
    assert statut == 400 and attendu in rep["erreur"]


def test_qpv_refuse_si_non_configure(service):
    service.qpv = None
    statut, rep = appel(service, "POST", "/api/traitements", corps=FICHIER, options={"qpv": True})
    assert statut == 400 and "QPV" in rep["erreur"]


def test_isolation_entre_utilisateurs_et_nom_de_fichier(service):
    file = []
    statut, rep = appel(service, "POST", "/api/traitements", corps=FICHIER, nom="../../etc/passwd.xlsx", file=file)
    assert statut == 202 and file == [rep["id"]]
    tid = rep["id"]
    etat = appel(service, "GET", f"/api/traitements/{tid}")[1]
    assert etat["fichier"] == "passwd.xlsx" and etat["statut"] == "en_attente" and "proprietaire" not in etat
    assert appel(service, "GET", f"/api/traitements/{tid}", user=BOB)[0] == 404
    assert appel(service, "DELETE", f"/api/traitements/{tid}", user=BOB)[0] == 404
    assert appel(service, "GET", "/api/traitements", user=BOB)[1]["traitements"] == []
    assert [t["id"] for t in appel(service, "GET", "/api/traitements")[1]["traitements"]] == [tid]
    assert appel(service, "GET", "/api/traitements/..%2F..%2Fetc")[0] == 404


@pytest.mark.reseau
def test_cycle_complet(service):
    os.environ["GEOCODAGE_IA_FOURNISSEUR"] = "simulation"
    try:
        an = appel(service, "POST", "/api/analyse", corps=FICHIER)[1]
        assert an["onglets"][0]["detection"]["adresse"] == ["Adresse"]
        tid = appel(service, "POST", "/api/traitements", corps=FICHIER, options={"ia": True})[1]["id"]
        etat = service.executer(tid)
    finally:
        os.environ.pop("GEOCODAGE_IA_FOURNISSEUR")
    assert etat["statut"] == "termine", etat.get("erreur")
    assert etat["resume"]["Corrigé par IA"] == 3 and etat["resume"]["Non localisé"] == 3
    # RGPD : le fichier source est efface apres traitement
    assert not any("/entree/" in c for c in service.s.lister(f"traitements/{tid}/"))
    e = appel(service, "GET", f"/api/traitements/{tid}")[1]
    assert e["synthese"]["lignes"] == 9 and e["avancement"]["pourcentage"] == 100
    excel = e["synthese"]["fichiers"]["excel"]
    statut, donnees = appel(service, "GET", f"/api/traitements/{tid}/fichiers/{excel}")
    assert statut == 200 and donnees[:2] == b"PK"
    # Seuls les fichiers de resultat listes sont telechargeables
    assert appel(service, "GET", f"/api/traitements/{tid}/fichiers/etat.json")[0] == 404
    assert appel(service, "GET", f"/api/traitements/{tid}/fichiers/{excel}", user=BOB)[0] == 404
    assert appel(service, "DELETE", f"/api/traitements/{tid}")[0] == 204
    assert service.s.lister(f"traitements/{tid}/") == []


def test_erreur_moteur_remontee(service):
    tid = appel(service, "POST", "/api/traitements", corps=b"a;b\n1;2\n", nom="sans_adresse.csv")[1]["id"]
    etat = service.executer(tid)
    assert etat["statut"] == "erreur" and "adresse" in etat["erreur"].lower()
    assert not any("/entree/" in c for c in service.s.lister(f"traitements/{tid}/"))


def test_purge(service):
    tid = appel(service, "POST", "/api/traitements", corps=FICHIER)[1]["id"]
    assert service.purger(jours=30) == 0
    assert service.purger(jours=-1) == 1 and service.s.lister(f"traitements/{tid}/") == []
