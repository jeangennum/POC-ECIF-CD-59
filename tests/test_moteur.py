# -*- coding: utf-8 -*-
"""Tests du moteur. Les tests marques `reseau` appellent la Geoplateforme IGN
(lancer avec : pytest -m "not reseau" pour les ignorer hors connexion)."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest

RACINE = Path(__file__).resolve().parents[1]
MOTEUR = RACINE / "moteur"
sys.path.insert(0, str(MOTEUR))

import geocodage_ban as gb  # noqa: E402
import ia_reprise  # noqa: E402
import qpv  # noqa: E402

DONNEES = Path(__file__).parent / "donnees"


# ---------------------------------------------------------------- QPV -------

def _ref_carre(tmp_path):
    """Un carre de 1 km de cote en Lambert 93, avec un trou au centre."""
    ext = [[700000, 7000000], [701000, 7000000], [701000, 7001000], [700000, 7001000], [700000, 7000000]]
    trou = [[700400, 7000400], [700600, 7000400], [700600, 7000600], [700400, 7000600], [700400, 7000400]]
    gj = {"type": "FeatureCollection", "features": [{
        "type": "Feature", "properties": {"CODE_QP": "QN05999T", "LIB_QP": "Quartier test", "LIB_COM": "Ville"},
        "geometry": {"type": "Polygon", "coordinates": [ext, trou]}}]}
    f = tmp_path / "qpv.geojson"
    f.write_text(json.dumps(gj), encoding="utf-8")
    return qpv.ReferentielQPV(f, vers_lambert93=None)


def test_qpv_dedans_dehors_trou(tmp_path):
    ref = _ref_carre(tmp_path)
    assert ref.localiser(700100, 7000100)[3] == 0                 # dans le quartier
    assert ref.localiser(700500, 7000500)[3] == pytest.approx(100)  # dans le trou : 100 m du bord
    code, nom, commune, d = ref.localiser(701300, 7000500)         # 300 m a l'est
    assert (code, nom, commune, round(d)) == ("QN05999T", "Quartier test", "Ville", 300)
    assert ref.localiser(701600, 7000500) is None                  # au-dela de 500 m


def test_qpv_enrichir_ignore_les_communes(tmp_path):
    ref = _ref_carre(tmp_path)
    res = pd.DataFrame({"x_l93": [700100, 700100, ""], "y_l93": [7000100, 7000100, ""],
                        "qualite_geocodage": ["à l'adresse", "à la commune", "non localisé"]})
    qpv.enrichir(res, ref)
    assert list(res["qpv_situation"]) == ["dans le QPV", "non calcule (localisation trop imprecise)", ""]


def test_qpv_fichier_wgs84_reel():
    """Contours QPV 2015 du Nord (IGN, Licence Ouverte) : la mairie d'Anzin est hors
    QPV, la place de la Republique d'Anzin dans le QP059020 ou a proximite."""
    import importlib
    sys.argv = ["test"]
    g = importlib.import_module("geocodage_ban")
    ref = qpv.ReferentielQPV(DONNEES / "qpv_2015_nord_test.geojson", g.vers_lambert93)
    assert len(ref.quartiers) > 100
    gj = json.loads((DONNEES / "qpv_2015_nord_test.geojson").read_text(encoding="utf-8"))
    f = next(f for f in gj["features"] if f["properties"]["code_qp"] == "QP059020")
    lon, lat = f["geometry"]["coordinates"][0][0][0]          # un sommet du contour
    t = ref.localiser(*g.vers_lambert93(lon, lat))
    assert t is not None and t[0] == "QP059020" and t[3] < 1
    xs, ys = zip(*[g.vers_lambert93(*p) for p in f["geometry"]["coordinates"][0][0]])
    t = ref.localiser(sum(xs) / len(xs) + 2000, sum(ys) / len(ys) + 2000, rayon=50)
    assert t is None or t[0] != "QP059020"


# ---------------------------------------------------------------- IA --------

def test_ia_ne_garde_que_les_identifiants_demandes():
    def faux(lot):
        return [{"id": a["id"], "exploitable": True, "voie": "Rue X"} for a in lot] + \
               [{"id": "intrus", "exploitable": True, "voie": "Rue Y"}]
    adresses = [{"id": f"a{i}", "lignes": ["1 rue x"]} for i in range(45)]
    sortie = ia_reprise.proposer(adresses, journal=lambda m: None, appel=faux)
    assert set(sortie) == {f"a{i}" for i in range(45)}      # 3 lots de 20 max, intrus rejete


def test_ia_erreur_totale_remontee_erreur_partielle_toleree():
    appels = []

    def tout_echoue(lot):
        raise ia_reprise.ErreurIA("quota")
    with pytest.raises(ia_reprise.ErreurIA):
        ia_reprise.proposer([{"id": "a0"}], journal=lambda m: None, appel=tout_echoue)

    def un_sur_deux(lot):
        appels.append(1)
        if lot[0]["id"] == "a0":
            raise ia_reprise.ErreurIA("quota")
        return [{"id": a["id"], "exploitable": False, "propositions": []} for a in lot]
    sortie = ia_reprise.proposer([{"id": f"a{i}"} for i in range(40)], journal=lambda m: None,
                                 appel=un_sur_deux)
    n = ia_reprise.TAILLE_LOT
    assert len(sortie) == 40 - n and len(appels) == -(-40 // n)


def test_ia_donnees_envoyees_limitees_a_l_adresse():
    """Le message envoye au modele ne contient que les champs d'adresse."""
    vus = []
    ia_reprise.proposer([{"id": "a0", "lignes": ["305 Rue Guyemer"], "code_postal": "59500",
                          "commune": "DOUAI", "voies_ban": ["Rue Georges Guynemer"]}],
                        journal=lambda m: None, appel=lambda lot: vus.extend(lot) or [])
    assert set(vus[0]) <= {"id", "lignes", "code_postal", "commune", "resultat_actuel", "voies_ban"}


def test_simulation_corrige_une_faute_de_frappe():
    os.environ["GEOCODAGE_IA_FOURNISSEUR"] = "simulation"
    try:
        out = ia_reprise.proposer([{"id": "a0", "lignes": ["305 Rue Guyemer"], "code_postal": "59500",
                                    "commune": "DOUAI", "voies_ban": ["Rue Georges Guynemer", "Rue de Waremme"]}],
                                  journal=lambda m: None)
    finally:
        os.environ.pop("GEOCODAGE_IA_FOURNISSEUR")
    meilleure = out["a0"]["propositions"][0]
    assert meilleure["voie"] == "Rue Georges Guynemer" and meilleure["numero"] == "305"
    assert 0 <= meilleure["confiance"] <= 100


def test_normalisation_des_propositions():
    """Confiance bornee a 0-100, 3 propositions maximum, ancien format accepte."""
    n = ia_reprise.normaliser({"id": "a", "exploitable": True, "explication": "", "propositions": [
        {"voie": f"Rue {i}", "confiance": c} for i, c in enumerate([150, -3, "70", "haute"])]})
    assert [p["confiance"] for p in n["propositions"]] == [100, 0, 70]
    assert ia_reprise.normaliser({"id": "a", "exploitable": True, "voie": "Rue X",
                                  "confiance": "moyenne"})["propositions"][0]["confiance"] == 65
    assert not ia_reprise.normaliser({"id": "a", "exploitable": True, "propositions": []})["exploitable"]


def test_viabilite():
    """Taux de viabilite : faute de frappe confirmee haut, voie differente plafonnee."""
    s = {"numero": "305", "voie": "RUE GUYEMER", "lieu_dit": "", "lignes_brutes": ["305 RUE GUYEMER"]}
    r = {"score": 0.92, "voie": "Rue Georges Guynemer", "label": "305 Rue Georges Guynemer 59500 Douai"}
    b = ((100, "housenumber", "fiable", "conforme", 0.9), r, "6-IA")
    assert gb.viabilite(s, {"numero": "305", "voie": "Rue Georges Guynemer", "confiance": 90}, b) >= 85
    s2 = {"numero": "12", "voie": "RUE DE PARIS", "lieu_dit": "", "lignes_brutes": ["12 RUE DE PARIS"]}
    r2 = {"score": 0.9, "voie": "Rue Nationale", "label": "12 Rue Nationale 59000 Lille"}
    b2 = ((100, "housenumber", "fiable", "conforme", 0.4), r2, "6-IA")
    assert gb.viabilite(s2, {"numero": "12", "voie": "Rue Nationale", "confiance": 95}, b2) < gb.SEUIL_IA_APPLIQUEE
    assert gb.viabilite(s, {"voie": "Rue X", "confiance": 90}, None) == 0


# ------------------------------------------------------- bout en bout -------

ADRESSES = pd.DataFrame({
    "Equipement": ["Equipement A", "Equipement B", "Equipement C", "Equipement D", "Equipement E"],
    "Adresse": ["2 Place du Général de Gaulle", "305 Rue Guyemer", "1 Rue Georges Lefèvre",
                "26 bis Rue des Près", "Inconnue"],
    "CP": ["59800", "59500", "59000", "59440", "59000"],
    "Ville": ["LILLE", "DOUAI", "LILLE", "AVESNES SUR HELPE", "LILLE"],
})


@pytest.mark.reseau
def test_bout_en_bout_avec_ia_simulee_et_qpv(tmp_path):
    entree = tmp_path / "adresses.xlsx"
    # Repete 4 fois : la detection automatique du code postal s'appuie sur des
    # valeurs qui se repetent (un identifiant, lui, ne se repete pas).
    pd.concat([ADRESSES] * 4, ignore_index=True).to_excel(entree, index=False)
    sortie, avancement = tmp_path / "res", tmp_path / "avancement.json"
    env = dict(os.environ, GEOCODAGE_IA_FOURNISSEUR="simulation")

    # 1. Analyse (detection des colonnes, sans geocodage)
    analyse = tmp_path / "analyse.json"
    subprocess.run([sys.executable, "-I", str(MOTEUR / "geocodage_ban.py"), str(entree), "--analyse",
                    str(analyse)], check=True, capture_output=True, env=env)
    det = json.loads(analyse.read_text(encoding="utf-8"))["onglets"][0]["detection"]
    assert det["adresse"] == ["Adresse"] and det["code_postal"] == "CP" and det["commune"] == "Ville"

    # 2. Traitement complet
    p = subprocess.run([sys.executable, "-I", str(MOTEUR / "geocodage_ban.py"), str(entree), "--sortie",
                        str(sortie), "--ia", "--qpv", str(DONNEES / "qpv_2015_nord_test.geojson"),
                        "--progression", str(avancement)], capture_output=True, text=True, env=env)
    assert p.returncode == 0, p.stdout[-3000:] + p.stderr[-3000:]
    assert json.loads(avancement.read_text(encoding="utf-8"))["pourcentage"] == 100
    syn = json.loads((sortie / "synthese.json").read_text(encoding="utf-8"))
    statuts = {s["statut"]: s["lignes"] for s in syn["par_statut"]}
    assert sum(statuts.values()) == 20
    assert syn["ia"]["appliquees"] >= 1 and syn["ia"]["seuil_appliquee"] == 75
    assert all(0 <= (l.get("viabilite_ia") or 0) <= 100 for l in syn["a_relire"])
    assert statuts["Corrigé par IA"] >= 1          # Guyemer -> Georges Guynemer
    for nom in ("excel", "csv_norme", "geojson"):
        assert (sortie / syn["fichiers"][nom]).exists()
    res = pd.read_csv(sortie / syn["fichiers"]["csv"][0], sep=";", dtype=str)
    guy = res[res["Adresse"] == "305 Rue Guyemer"].iloc[0]
    assert guy["statut"] == "Corrigé par IA" and "Guynemer" in guy["adresse_geocodee"]
    assert res[res["Adresse"] == "Inconnue"].iloc[0]["statut"] == "Non localisé"
    assert "qpv_situation" in res.columns
    gj = json.loads((sortie / syn["fichiers"]["geojson"]).read_text(encoding="utf-8"))
    assert 12 <= len(gj["features"]) <= 16 and gj["features"][0]["geometry"]["type"] == "Point"


# ------------------------------------------------ agent Copilot Studio -------

def _faux_directline(secret_attendu="s3cret", repondre=True):
    """Serveur Direct Line minimal : accueil puis reponse JSON (comme un prompt Copilot Studio)."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    etat = {"recu": None}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _json(self, code, obj):
            b = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def _autorise(self):
            if self.headers.get("Authorization") != f"Bearer {secret_attendu}":
                self._json(403, {"error": {"code": "BadArgument"}})
                return False
            return True

        def do_POST(self):
            if not self._autorise():
                return
            corps = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
            if self.path == "/v3/directline/conversations":
                return self._json(201, {"conversationId": "c1"})
            etat["recu"] = corps
            self._json(200, {"id": "c1|0001"})

        def do_GET(self):
            if not self._autorise():
                return
            acts = [{"type": "message", "from": {"id": "bot"}, "text": "Bonjour, je suis l'agent adresses."}]
            if etat["recu"] and repondre:
                lot = json.loads(etat["recu"]["text"])["adresses"]
                rep = {"corrections": [{"id": a["id"], "exploitable": True, "explication": "", "propositions": [
                    {"numero": "305", "voie": "Rue Georges Guynemer", "lieu_dit": "", "complement": "",
                     "code_postal": "59500", "commune": "DOUAI", "confiance": 92,
                     "explication": "faute de frappe"}]} for a in lot]}
                acts.append({"type": "message", "from": {"id": "bot"},
                             "text": "```json\n" + json.dumps(rep, ensure_ascii=False) + "\n```"})
            self._json(200, {"activities": acts, "watermark": "2"})

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}/v3/directline", etat


def test_copilot_studio_direct_line():
    srv, base, etat = _faux_directline()
    try:
        lot = [{"id": "a0", "lignes": ["305 Rue Guyemer"], "code_postal": "59500", "commune": "DOUAI",
                "voies_ban": ["Rue Georges Guynemer"]}]
        out = ia_reprise._appel_copilot(lot, base=base, secret="s3cret", delai=10, pause=0.05)
        assert out[0]["propositions"][0]["voie"] == "Rue Georges Guynemer"
        # Seuls les champs d'adresse partent vers l'agent.
        assert set(json.loads(etat["recu"]["text"])["adresses"][0]) <= {
            "id", "lignes", "code_postal", "commune", "resultat_actuel", "voies_ban"}
        with pytest.raises(ia_reprise.ErreurIA, match="secret Direct Line refuse"):
            ia_reprise._appel_copilot(lot, base=base, secret="mauvais", delai=5, pause=0.05)
    finally:
        srv.shutdown()


def test_copilot_studio_sans_reponse_json():
    srv, base, _ = _faux_directline(repondre=False)
    try:
        with pytest.raises(ia_reprise.ErreurIA, match="pas de reponse JSON"):
            ia_reprise._appel_copilot([{"id": "a0"}], base=base, secret="s3cret", delai=1, pause=0.05)
    finally:
        srv.shutdown()


# ------------------------------- Excel "a reprendre" puis reintegration -------

@pytest.mark.reseau
def test_excel_a_reprendre_puis_reintegration(tmp_path):
    entree = tmp_path / "adresses.xlsx"
    pd.concat([ADRESSES] * 4, ignore_index=True).to_excel(entree, index=False)
    sortie = tmp_path / "res"
    p = subprocess.run([sys.executable, "-I", str(MOTEUR / "geocodage_ban.py"), str(entree), "--sortie",
                        str(sortie)], capture_output=True, text=True)
    assert p.returncode == 0, p.stdout[-3000:] + p.stderr[-3000:]
    syn = json.loads((sortie / "synthese.json").read_text(encoding="utf-8"))
    reprise = sortie / syn["fichiers"]["a_reprendre"]
    a = pd.read_excel(reprise, sheet_name="A reprendre", dtype=str, keep_default_na=False)
    # Seuls les 4 statuts finaux non reussis, et seulement les champs d'adresse
    assert set(a["statut"]) <= set(gb.STATUTS_REPRISE) and len(a) == syn["a_reprendre"]["lignes"] > 0
    assert "Equipement" not in a.columns and "ia_voie" in a.columns
    assert "Réussi à l'adresse" not in set(a["statut"])
    guy = a["adresse_initiale"].str.contains("Guyemer")
    assert guy.sum() == 4 and "Guynemer" in a.loc[guy, "voies_ban_proches"].iloc[0]

    # L'agent remplit l'Excel : Guyemer corrige, Inconnue inexploitable, une ligne refusee
    a.loc[guy, ["ia_decision", "ia_numero", "ia_voie", "ia_confiance", "ia_explication"]] = \
        ["exploitable", "305", "Rue Georges Guynemer", "92", "faute de frappe"]
    inc = a["adresse_initiale"].str.startswith("Inconnue")
    a.loc[inc, "ia_decision"] = "inexploitable"
    a.loc[guy.idxmax(), "validation_agent"] = "non"
    complete = tmp_path / "a_reprendre_complete.xlsx"
    a.to_excel(complete, sheet_name="A reprendre", index=False)

    base = sortie / syn["fichiers"]["excel"]
    sortie2 = tmp_path / "res2"
    p = subprocess.run([sys.executable, "-I", str(MOTEUR / "geocodage_ban.py"), str(base), "--reintegrer",
                        str(complete), "--sortie", str(sortie2)], capture_output=True, text=True)
    assert p.returncode == 0, p.stdout[-3000:] + p.stderr[-3000:]
    syn2 = json.loads((sortie2 / "synthese.json").read_text(encoding="utf-8"))
    bilan = syn2["reintegration"]
    assert bilan["appliquees"] == 3 and bilan["refusees"] == 1 and bilan["non_retrouvees"] == 0
    assert bilan["apres"]["Corrigé par IA"] == bilan["avant"]["Corrigé par IA"] + 3
    st2 = {s["statut"]: s["lignes"] for s in syn2["par_statut"]}
    assert sum(st2.values()) == 20 and st2["Corrigé par IA"] == 3
    res = pd.read_csv(sortie2 / syn2["fichiers"]["csv"][0], sep=";", dtype=str, keep_default_na=False)
    assert "Equipement" in res.columns                     # l'Excel de base garde toutes les colonnes
    g = res[res["Adresse"] == "305 Rue Guyemer"]
    assert (g["statut"] == "Corrigé par IA").sum() == 3 and "Guynemer" in g.iloc[1]["adresse_geocodee"]
    assert res[res["Adresse"] == "Inconnue"]["decision_ia"].str.startswith("adresse jugee inexploitable").all()
    # Le nouvel Excel "a reprendre" ne contient plus les lignes corrigees
    a2 = pd.read_excel(sortie2 / syn2["fichiers"]["a_reprendre"], dtype=str, keep_default_na=False)
    assert a2["adresse_initiale"].str.contains("Guyemer").sum() == 1
    # Une 2e reintegration du meme fichier ne double rien (les corriges ne sont plus "a reprendre")
    p = subprocess.run([sys.executable, "-I", str(MOTEUR / "geocodage_ban.py"),
                        str(sortie2 / syn2["fichiers"]["excel"]), "--reintegrer", str(complete), "--sortie",
                        str(tmp_path / "res3")], capture_output=True, text=True)
    assert p.returncode == 0, p.stdout[-3000:] + p.stderr[-3000:]
    syn3 = json.loads((tmp_path / "res3" / "synthese.json").read_text(encoding="utf-8"))
    assert {s["statut"]: s["lignes"] for s in syn3["par_statut"]}["Corrigé par IA"] == 3
