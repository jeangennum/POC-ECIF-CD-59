# -*- coding: utf-8 -*-
"""
Service des traitements de geocodage, independant d'Azure Functions.

Cycle de vie d'un traitement (identifiant UUID) :
  creer()     : enregistre le fichier depose + etat "en_attente"
  executer()  : lance le moteur (sous-processus), met a jour l'avancement,
                depose les resultats, SUPPRIME le fichier source (RGPD)
  etat()      : etat + avancement + synthese (pour la web part)
  fichier()   : telechargement d'un resultat (liste fermee de noms)
  reintegrer(): depot de l'Excel "a reprendre" complete par l'agent IA ; executer()
                met alors a jour l'Excel de base et les statistiques du meme traitement
  annuler()   : arret a la demande (le sous-processus moteur est tue, rien n'est conserve)
  supprimer() / purger() : effacement a la demande / apres N jours

Stockage : StockageLocal (developpement) ou StockageBlob (Azure Storage).
Chaque traitement appartient a l'utilisateur qui l'a depose ; personne
d'autre ne peut le lire.
"""

import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import uuid
from pathlib import Path

EXTENSIONS = {".xlsx", ".xlsm", ".xls", ".csv", ".txt"}
TAILLE_MAX = int(os.environ.get("GEOCODAGE_TAILLE_MAX_MO", "50")) * 1024 * 1024
DUREE_CONSERVATION_JOURS = int(os.environ.get("GEOCODAGE_CONSERVATION_JOURS", "30"))
DUREE_MAX_S = int(os.environ.get("GEOCODAGE_DUREE_MAX_S", str(4 * 3600)))
RE_ID = re.compile(r"^[0-9a-f]{32}$")
# Un traitement "en cours" dont le serveur n'a pas donne signe de vie depuis ce delai est
# considere comme interrompu (redemarrage de la Function, depassement de memoire...).
SILENCE_MAX_S = int(os.environ.get("GEOCODAGE_SILENCE_MAX_S", "600"))
EN_COURS = ("en_attente", "en_cours")


class ErreurUtilisateur(ValueError):
    """Erreur a afficher telle quelle a l'utilisateur (HTTP 400)."""


class Introuvable(LookupError):
    """Traitement inexistant ou appartenant a un autre utilisateur (HTTP 404)."""


def maintenant():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def chemin_moteur():
    for c in (os.environ.get("GEOCODAGE_MOTEUR"),
              Path(__file__).resolve().parent / "moteur" / "geocodage_ban.py",
              Path(__file__).resolve().parents[1] / "moteur" / "geocodage_ban.py"):
        if c and Path(c).exists():
            return Path(c)
    raise FileNotFoundError("Moteur geocodage_ban.py introuvable (variable GEOCODAGE_MOTEUR).")


def env_moteur():
    """Environnement du sous-processus moteur : sur Azure Functions, les dependances
    (pandas...) sont dans .python_packages, ajoute au sys.path du worker mais pas
    toujours a PYTHONPATH. On transmet donc le sys.path courant."""
    env = dict(os.environ)
    ici = Path(__file__).resolve().parent
    chemins = [str(ici / ".python_packages" / "lib" / "site-packages"),
               f"/home/site/wwwroot/.python_packages/lib/site-packages"]
    # seulement les dossiers de paquets, jamais la bibliotheque standard d'un autre Python
    chemins += [p for p in sys.path if p and ("site-packages" in p or "python_packages" in p)]
    chemins = [c for c in chemins if Path(c).is_dir()]
    if env.get("PYTHONPATH"):
        chemins.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(dict.fromkeys(chemins))
    return env


def diagnostic_python():
    """Aide au diagnostic quand le moteur ne trouve pas ses dependances."""
    try:
        import importlib.util
        pandas_parent = bool(importlib.util.find_spec("pandas"))
    except Exception:  # noqa: BLE001
        pandas_parent = False
    return (f" [python={sys.executable} {sys.version.split()[0]} ; pandas visible par la Function : "
            f"{'oui' if pandas_parent else 'non'} ; PYTHONPATH moteur={env_moteur().get('PYTHONPATH', '')[:400]}]")


def nom_sur(nom):
    """Nom de fichier sans chemin ni caractere exotique, extension conservee."""
    nom = Path(str(nom or "")).name
    nom = unicodedata.normalize("NFKD", nom).encode("ascii", "ignore").decode()
    nom = re.sub(r"[^A-Za-z0-9._ -]+", "_", nom).strip(" .")[:120]
    return nom or "fichier.xlsx"


def verifier_fichier(nom, contenu):
    nom = nom_sur(nom)
    ext = Path(nom).suffix.lower()
    if ext not in EXTENSIONS:
        raise ErreurUtilisateur(f"Format non pris en charge ({ext or 'sans extension'}) : "
                                f"deposez un fichier Excel (.xlsx, .xls) ou CSV.")
    if not contenu:
        raise ErreurUtilisateur("Le fichier est vide.")
    if len(contenu) > TAILLE_MAX:
        raise ErreurUtilisateur(f"Fichier trop volumineux ({len(contenu) // 1048576} Mo, "
                                f"maximum {TAILLE_MAX // 1048576} Mo).")
    signatures = {".xlsx": b"PK", ".xlsm": b"PK", ".xls": b"\xd0\xcf\x11\xe0"}
    sig = signatures.get(ext)
    if sig and not contenu.startswith(sig):
        raise ErreurUtilisateur("Le contenu ne correspond pas a un fichier Excel valide.")
    return nom


def options_valides(options):
    """Ne garde que les options connues, avec des types surs."""
    o = options or {}
    sortie = {"ia": bool(o.get("ia")), "qpv": bool(o.get("qpv"))}
    if o.get("feuille"):
        sortie["feuille"] = str(o["feuille"])[:100]
    col = o.get("colonnes") or {}
    if col.get("adresse"):
        sortie["colonnes_adresse"] = [str(c)[:200] for c in list(col["adresse"])[:6]]
    for cle in ("code_postal", "code_insee", "commune"):
        if col.get(cle):
            sortie[f"colonne_{cle}"] = str(col[cle])[:200]
    return sortie


# =============================================================================
# STOCKAGE
# =============================================================================

class StockageLocal:
    def __init__(self, dossier):
        self.racine = Path(dossier).resolve()
        self.racine.mkdir(parents=True, exist_ok=True)

    def _p(self, cle):
        p = (self.racine / cle).resolve()
        if self.racine.resolve() not in p.parents:
            raise ValueError("chemin hors du stockage")
        return p

    def ecrire(self, cle, donnees):
        p = self._p(cle)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_bytes(donnees)
        tmp.replace(p)

    def lire(self, cle):
        p = self._p(cle)
        if not p.exists():
            raise Introuvable(cle)
        return p.read_bytes()

    def existe(self, cle):
        return self._p(cle).exists()

    def lister(self, prefixe):
        base = self._p(prefixe) if prefixe else self.racine
        if not base.exists():
            return []
        return [str(p.relative_to(self.racine)).replace(os.sep, "/") for p in base.rglob("*") if p.is_file()]

    def supprimer_prefixe(self, prefixe):
        p = self._p(prefixe)
        if p.is_dir():
            shutil.rmtree(p)
        elif p.exists():
            p.unlink()


class StockageBlob:
    """Azure Blob Storage. Identite managee (AZURE_STORAGE_ACCOUNT_URL) ou chaine de
    connexion (AzureWebJobsStorage, en local avec Azurite)."""

    def __init__(self, conteneur="geocodage"):
        from azure.storage.blob import BlobServiceClient
        url = os.environ.get("GEOCODAGE_STORAGE_ACCOUNT_URL")
        if url:
            from azure.identity import DefaultAzureCredential
            service = BlobServiceClient(url, credential=DefaultAzureCredential())
        else:
            service = BlobServiceClient.from_connection_string(os.environ["AzureWebJobsStorage"])
        self.c = service.get_container_client(conteneur)
        if not self.c.exists():
            self.c.create_container()

    def ecrire(self, cle, donnees):
        self.c.upload_blob(cle, donnees, overwrite=True)

    def lire(self, cle):
        from azure.core.exceptions import ResourceNotFoundError
        try:
            return self.c.download_blob(cle).readall()
        except ResourceNotFoundError as exc:
            raise Introuvable(cle) from exc

    def existe(self, cle):
        return self.c.get_blob_client(cle).exists()

    def lister(self, prefixe):
        return [b.name for b in self.c.list_blobs(name_starts_with=prefixe)]

    def supprimer_prefixe(self, prefixe):
        for nom in self.lister(prefixe):
            self.c.delete_blob(nom)


def stockage_par_defaut():
    if os.environ.get("GEOCODAGE_STOCKAGE", "blob") == "local":
        return StockageLocal(os.environ.get("GEOCODAGE_DOSSIER_LOCAL", "donnees_locales"))
    return StockageBlob(os.environ.get("GEOCODAGE_CONTENEUR", "geocodage"))


# =============================================================================
# SERVICE
# =============================================================================

class Service:
    def __init__(self, stockage, qpv_geojson=None):
        self.s = stockage
        qpv = qpv_geojson or os.environ.get("GEOCODAGE_QPV_GEOJSON")
        if qpv and not Path(qpv).is_absolute() and not Path(qpv).exists():
            qpv = Path(__file__).resolve().parent / qpv   # chemin relatif au package deploye
        self.qpv = str(Path(qpv).resolve()) if qpv else None
        self.verrou = threading.Lock()

    # ---- etat ----------------------------------------------------------------
    def _cle(self, tid, nom=""):
        if not RE_ID.match(tid or ""):
            raise Introuvable(tid)
        return f"traitements/{tid}/{nom}"

    def _lire_etat(self, tid):
        return json.loads(self.s.lire(self._cle(tid, "etat.json")))

    def _ecrire_etat(self, etat):
        self.s.ecrire(self._cle(etat["id"], "etat.json"),
                      json.dumps(etat, ensure_ascii=False, indent=1).encode("utf-8"))

    def _maj(self, tid, **champs):
        with self.verrou:
            etat = self._lire_etat(tid)
            etat.update(champs)
            self._ecrire_etat(etat)
            return etat

    def etat(self, tid, utilisateur):
        etat = self._lire_etat(tid)
        if etat.get("proprietaire") != utilisateur:
            raise Introuvable(tid)        # meme reponse que "n'existe pas"
        etat["interrompu"] = interrompu(etat)
        if etat.get("statut") == "termine" and "synthese" not in etat:
            try:
                etat["synthese"] = json.loads(self.s.lire(self._cle(tid, "resultats/synthese.json")))
            except Introuvable:
                pass
        return etat

    def lister(self, utilisateur, limite=50):
        etats = []
        for cle in self.s.lister("traitements/"):
            if cle.endswith("/etat.json"):
                try:
                    e = json.loads(self.s.lire(cle))
                except Exception:
                    continue
                if e.get("proprietaire") == utilisateur:
                    etats.append({**{k: e.get(k) for k in ("id", "fichier", "statut", "cree_le", "termine_le",
                                                            "options", "resume", "reintegration", "operation",
                                                            "avancement")},
                                  "interrompu": interrompu(e)})
        return sorted(etats, key=lambda e: e.get("cree_le") or "", reverse=True)[:limite]

    # ---- analyse (avant traitement) ---------------------------------------------
    def analyser(self, nom, contenu):
        nom = verifier_fichier(nom, contenu)
        with tempfile.TemporaryDirectory(prefix="geoc_") as d:
            entree, sortie = Path(d) / nom, Path(d) / "analyse.json"
            entree.write_bytes(contenu)
            p = subprocess.run([sys.executable, str(chemin_moteur()), str(entree), "--analyse", str(sortie)],
                               capture_output=True, text=True, timeout=300, env=env_moteur())
            if p.returncode != 0 or not sortie.exists():
                msg = derniere_erreur(p.stderr or p.stdout)
                if "No module named" in msg:
                    msg += diagnostic_python()
                raise ErreurUtilisateur("Fichier illisible : " + msg)
            return json.loads(sortie.read_text(encoding="utf-8"))

    # ---- creation / execution ---------------------------------------------------
    def creer(self, nom, contenu, options, utilisateur):
        nom = verifier_fichier(nom, contenu)
        options = options_valides(options)
        if options["qpv"] and not (self.qpv and Path(self.qpv).exists()):
            raise ErreurUtilisateur("Le croisement QPV n'est pas configure sur le serveur "
                                    "(variable GEOCODAGE_QPV_GEOJSON).")
        tid = uuid.uuid4().hex
        self.s.ecrire(self._cle(tid, f"entree/{nom}"), contenu)
        self._ecrire_etat({"id": tid, "proprietaire": utilisateur, "fichier": nom, "taille": len(contenu),
                           "options": options, "statut": "en_attente", "cree_le": maintenant(),
                           "avancement": {"pourcentage": 0, "etape": "en file d'attente"}})
        return tid

    def reintegrer(self, tid, nom, contenu, utilisateur):
        """Depot de l'Excel 'a reprendre' complete : le traitement repasse en file."""
        etat = self.etat(tid, utilisateur)
        if etat.get("statut") != "termine":
            raise ErreurUtilisateur("Le traitement doit etre termine avant de reintegrer les corrections.")
        nom = verifier_fichier(nom, contenu)
        if Path(nom).suffix.lower() not in (".xlsx", ".xlsm"):
            raise ErreurUtilisateur("Deposez l'Excel 'a reprendre' complete (.xlsx).")
        self.s.ecrire(self._cle(tid, f"reprise/{nom}"), contenu)
        etat.pop("synthese", None)
        return self._maj(tid, statut="en_attente", operation="reintegration", fichier_reprise=nom,
                         resume_avant=etat.get("resume"), erreur=None, annule=None, vu_le=maintenant(),
                         avancement={"pourcentage": 0, "etape": "reintegration en file d'attente"})

    def _demarrer(self, tid):
        """Passe en cours, sauf si le traitement a ete arrete entre-temps (None)."""
        with self.verrou:
            etat = self._lire_etat(tid)
            if etat.get("statut") not in EN_COURS or etat.get("annule"):
                return None
            etat.update(statut="en_cours", debut_le=maintenant(), vu_le=maintenant())
            self._ecrire_etat(etat)
            return etat

    def annuler(self, tid, utilisateur):
        """Arret demande par l'utilisateur. Le processus qui execute le traitement le voit
        a son prochain point de controle (3 s au plus) et tue le moteur. Un traitement
        interrompu (serveur redemarre) est simplement marque comme arrete."""
        etat = self.etat(tid, utilisateur)
        if etat.get("statut") not in EN_COURS:
            raise ErreurUtilisateur("Ce traitement n'est plus en cours.")
        if etat.get("operation") == "reintegration":
            # l'Excel de base n'est pas modifie : le traitement redevient consultable
            etat = self._maj(tid, statut="termine", operation=None, annule=True, resume=etat.get("resume_avant"),
                             avancement={"pourcentage": 100, "etape": "termine"},
                             erreur_reintegration="réintégration arrêtée à votre demande")
            self.s.supprimer_prefixe(self._cle(tid, "reprise/"))
        else:
            etat = self._maj(tid, statut="annule", annule=True, termine_le=maintenant(),
                             avancement={**(etat.get("avancement") or {}), "etape": "arrêté à votre demande"})
            self.s.supprimer_prefixe(self._cle(tid, "entree/"))      # RGPD
        etat.pop("proprietaire", None)
        return etat

    def _executer_reintegration(self, tid, etat):
        if not self._demarrer(tid):
            return self._lire_etat(tid)
        syn = json.loads(self.s.lire(self._cle(tid, "resultats/synthese.json")))
        base = syn["fichiers"]["excel"]
        with tempfile.TemporaryDirectory(prefix="geoc_") as d:
            d = Path(d)
            (d / "base").mkdir()
            entree, reprise = d / "base" / base, d / etat["fichier_reprise"]
            sortie, avancement = d / "resultats", d / "avancement.json"
            entree.write_bytes(self.s.lire(self._cle(tid, f"resultats/{base}")))
            reprise.write_bytes(self.s.lire(self._cle(tid, f"reprise/{etat['fichier_reprise']}")))
            cmd = [sys.executable, str(chemin_moteur()), str(entree), "--reintegrer", str(reprise),
                   "--sortie", str(sortie), "--progression", str(avancement)]
            if etat["options"].get("qpv") and self.qpv:
                cmd += ["--qpv", str(self.qpv)]
            ok, texte = self._lancer(tid, cmd, d, avancement)
            if texte == ANNULE:
                self.s.supprimer_prefixe(self._cle(tid, "reprise/"))
                return self._lire_etat(tid)
            ok = ok and (sortie / "synthese.json").exists()
            if ok:
                for f in sortie.iterdir():
                    if f.is_file() and not f.name.startswith("cache_"):
                        self.s.ecrire(self._cle(tid, f"resultats/{f.name}"), f.read_bytes())
        # RGPD : l'Excel depose n'est pas conserve.
        self.s.supprimer_prefixe(self._cle(tid, "reprise/"))
        if not ok:
            # l'Excel de base n'a pas ete modifie : le traitement reste consultable
            return self._maj(tid, statut="termine", termine_le=maintenant(), operation=None,
                             resume=etat.get("resume_avant"), avancement={"pourcentage": 100, "etape": "termine"},
                             erreur_reintegration=(derniere_erreur(texte) or "la reintegration a echoue"))
        syn = json.loads(self.s.lire(self._cle(tid, "resultats/synthese.json")))
        return self._maj(tid, statut="termine", termine_le=maintenant(), operation=None,
                         resume={s["statut"]: s["lignes"] for s in syn["par_statut"]},
                         reintegration=syn.get("reintegration"), erreur_reintegration=None,
                         avancement={"pourcentage": 100, "etape": "termine"})

    def _lancer(self, tid, cmd, d, avancement):
        journal = d / "sortie_moteur.txt"
        with journal.open("w", encoding="utf-8") as fj:
            proc = subprocess.Popen(cmd, stdout=fj, stderr=subprocess.STDOUT, cwd=d, env=env_moteur())
            t0 = dernier = time.time()
            while proc.poll() is None:
                time.sleep(0.5)                 # fin detectee au plus vite
                if time.time() - dernier < 3:   # avancement publie (et arret verifie) toutes les 3 s
                    continue
                dernier = time.time()
                champs = {"vu_le": maintenant()}
                if avancement.exists():
                    try:
                        champs["avancement"] = json.loads(avancement.read_text(encoding="utf-8"))
                    except (ValueError, OSError):
                        pass
                with self.verrou:
                    etat = self._lire_etat(tid)
                    if etat.get("annule"):
                        proc.kill()
                        proc.wait()
                        return False, ANNULE
                    etat.update(champs)
                    self._ecrire_etat(etat)
                if time.time() - t0 > DUREE_MAX_S:
                    proc.kill()
        ok = proc.returncode == 0
        return ok, ("" if ok else journal.read_text(encoding="utf-8", errors="replace"))

    def executer(self, tid):
        etat = self._lire_etat(tid)
        if etat["statut"] not in ("en_attente", "en_cours"):
            return etat                       # deja traite (message rejoue)
        if etat.get("operation") == "reintegration":
            return self._executer_reintegration(tid, etat)
        o = etat["options"]
        if not self._demarrer(tid):
            return self._lire_etat(tid)       # arrete avant d'avoir commence
        with tempfile.TemporaryDirectory(prefix="geoc_") as d:
            d = Path(d)
            entree, sortie, avancement = d / etat["fichier"], d / "resultats", d / "avancement.json"
            entree.write_bytes(self.s.lire(self._cle(tid, f"entree/{etat['fichier']}")))
            cmd = [sys.executable, str(chemin_moteur()), str(entree), "--sortie", str(sortie),
                   "--progression", str(avancement)]
            if o.get("ia"):
                cmd.append("--ia")
            if o.get("qpv"):
                cmd += ["--qpv", str(self.qpv)]
            if o.get("feuille"):
                cmd += ["--feuille", o["feuille"]]
            if o.get("colonnes_adresse"):
                cmd += ["--colonnes-adresse", *o["colonnes_adresse"]]
            for cle, arg in (("colonne_code_postal", "--colonne-cp"), ("colonne_code_insee", "--colonne-insee"),
                             ("colonne_commune", "--colonne-commune")):
                if o.get(cle):
                    cmd += [arg, o[cle]]
            ok, texte = self._lancer(tid, cmd, d, avancement)
            if texte == ANNULE:
                self.s.supprimer_prefixe(self._cle(tid, "entree/"))
                return self._lire_etat(tid)
            ok = ok and (sortie / "synthese.json").exists()
            if ok:
                for f in sortie.iterdir():
                    if f.is_file() and not f.name.startswith("cache_"):
                        self.s.ecrire(self._cle(tid, f"resultats/{f.name}"), f.read_bytes())
        # RGPD : le fichier source n'est plus conserve une fois traite.
        self.s.supprimer_prefixe(self._cle(tid, "entree/"))
        if not ok:
            return self._maj(tid, statut="erreur", termine_le=maintenant(),
                             erreur=((derniere_erreur(texte) or "le traitement a echoue")
                                    + (diagnostic_python() if "No module named" in texte else "")))
        syn = json.loads(self.s.lire(self._cle(tid, "resultats/synthese.json")))
        resume = {s["statut"]: s["lignes"] for s in syn["par_statut"]}
        return self._maj(tid, statut="termine", termine_le=maintenant(), resume=resume,
                         avancement={"pourcentage": 100, "etape": "termine"})

    # ---- fichiers / suppression ---------------------------------------------------
    def fichier(self, tid, nom, utilisateur):
        etat = self.etat(tid, utilisateur)
        f = (etat.get("synthese") or {}).get("fichiers") or {}
        autorises = {f.get("excel"), f.get("csv_norme"), f.get("geojson"), f.get("a_reprendre"),
                     *(f.get("csv") or [])} - {None}
        if nom not in autorises:
            raise Introuvable(nom)
        return self.s.lire(self._cle(tid, f"resultats/{nom}"))

    def supprimer(self, tid, utilisateur):
        self.etat(tid, utilisateur)
        self.s.supprimer_prefixe(self._cle(tid))

    def purger(self, jours=DUREE_CONSERVATION_JOURS):
        limite = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=jours)).isoformat()
        n = 0
        for cle in self.s.lister("traitements/"):
            if cle.endswith("/etat.json"):
                e = json.loads(self.s.lire(cle))
                if (e.get("cree_le") or "") < limite:
                    self.s.supprimer_prefixe(cle.rsplit("/", 1)[0] + "/")
                    n += 1
        return n


ANNULE = "__annule__"


def interrompu(etat):
    """Vrai si un traitement en cours ne donne plus signe de vie (serveur redemarre...)."""
    if etat.get("statut") == "en_cours":
        vu = etat.get("vu_le") or etat.get("debut_le") or etat.get("cree_le")
        limite = SILENCE_MAX_S
    elif etat.get("statut") == "en_attente":
        vu = etat.get("vu_le") or etat.get("cree_le")
        limite = DUREE_MAX_S                 # file d'attente : un traitement long peut preceder
    else:
        return False
    try:
        age = (datetime.datetime.now(datetime.timezone.utc) - datetime.datetime.fromisoformat(vu)).total_seconds()
    except (TypeError, ValueError):
        return False
    return age > limite


def derniere_erreur(texte):
    """Derniere ligne d'erreur lisible du journal du moteur (sans pile Python)."""
    lignes = [l.strip() for l in (texte or "").replace("\r", "\n").splitlines() if l.strip()]
    for l in reversed(lignes):
        if re.match(r"^\w*(Error|Exception)\b|^(ValueError|KeyError|FileNotFoundError|ImportError)", l):
            return l.split(":", 1)[-1].strip()[:500]
    return lignes[-1][:500] if lignes else ""
