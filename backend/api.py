# -*- coding: utf-8 -*-
"""
Routes HTTP de l'API, communes a Azure Functions (function_app.py) et au
serveur de developpement (serveur_local.py).

  POST   /api/analyse                          corps = fichier ; en-tete X-Nom-Fichier
  POST   /api/traitements                      corps = fichier ; X-Nom-Fichier, X-Options (JSON)
  GET    /api/traitements                      historique de l'utilisateur
  GET    /api/traitements/{id}                 etat, avancement, synthese
  GET    /api/traitements/{id}/fichiers/{nom}  telechargement d'un resultat
  POST   /api/traitements/{id}/reintegration   corps = Excel "a reprendre" complete ; X-Nom-Fichier
  POST   /api/traitements/{id}/annulation      arret d'un traitement en attente ou en cours
  DELETE /api/traitements/{id}                 effacement immediat

Les en-tetes texte sont encodes avec encodeURIComponent cote navigateur.
"""

import json
import re
import urllib.parse

from traitements import ErreurUtilisateur, Introuvable

TYPES = {".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
         ".csv": "text/csv; charset=utf-8", ".geojson": "application/geo+json"}


def _json(statut, obj):
    return statut, {"Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store"}, \
        json.dumps(obj, ensure_ascii=False).encode("utf-8")


def _entete(en_tetes, nom):
    for k, v in en_tetes.items():
        if k.lower() == nom.lower():
            return urllib.parse.unquote(v)
    return ""


def traiter(service, methode, chemin, en_tetes, corps, utilisateur, mettre_en_file):
    """Retourne (statut, en-tetes, corps en octets)."""
    if not utilisateur:
        return _json(401, {"erreur": "authentification requise"})
    chemin = "/" + chemin.strip("/")
    try:
        if methode == "POST" and chemin == "/api/analyse":
            return _json(200, service.analyser(_entete(en_tetes, "X-Nom-Fichier"), corps))
        if methode == "POST" and chemin == "/api/traitements":
            try:
                options = json.loads(_entete(en_tetes, "X-Options") or "{}")
            except ValueError:
                raise ErreurUtilisateur("options illisibles")
            tid = service.creer(_entete(en_tetes, "X-Nom-Fichier"), corps, options, utilisateur)
            mettre_en_file(tid)
            return _json(202, {"id": tid})
        if methode == "GET" and chemin == "/api/traitements":
            return _json(200, {"traitements": service.lister(utilisateur)})
        m = re.fullmatch(r"/api/traitements/([0-9a-f]{32})", chemin)
        if m and methode == "GET":
            e = service.etat(m.group(1), utilisateur)
            e.pop("proprietaire", None)
            return _json(200, e)
        if m and methode == "DELETE":
            service.supprimer(m.group(1), utilisateur)
            return 204, {}, b""
        m = re.fullmatch(r"/api/traitements/([0-9a-f]{32})/annulation", chemin)
        if m and methode == "POST":
            return _json(200, service.annuler(m.group(1), utilisateur))
        m = re.fullmatch(r"/api/traitements/([0-9a-f]{32})/reintegration", chemin)
        if m and methode == "POST":
            service.reintegrer(m.group(1), _entete(en_tetes, "X-Nom-Fichier"), corps, utilisateur)
            mettre_en_file(m.group(1))
            return _json(202, {"id": m.group(1)})
        m = re.fullmatch(r"/api/traitements/([0-9a-f]{32})/fichiers/([^/]+)", chemin)
        if m and methode == "GET":
            nom = urllib.parse.unquote(m.group(2))
            donnees = service.fichier(m.group(1), nom, utilisateur)
            ext = "." + nom.rsplit(".", 1)[-1].lower()
            return 200, {"Content-Type": TYPES.get(ext, "application/octet-stream"),
                         "Content-Disposition": "attachment; filename*=UTF-8''" + urllib.parse.quote(nom),
                         "Cache-Control": "no-store"}, donnees
        return _json(404, {"erreur": "route inconnue"})
    except ErreurUtilisateur as exc:
        return _json(400, {"erreur": str(exc)})
    except Introuvable:
        return _json(404, {"erreur": "traitement introuvable"})
