# -*- coding: utf-8 -*-
"""
Azure Functions (modele Python v2) : API appelee par la web part SharePoint.

Authentification : App Service Authentication (« Easy Auth ») avec Microsoft
Entra ID, en mode « exiger l'authentification ». La plateforme valide le
jeton envoye par AadHttpClient (SPFx) et transmet l'identite dans
X-MS-CLIENT-PRINCIPAL-NAME. Les fonctions sont donc en auth_level ANONYMOUS
(pas de cle de fonction) : sans Easy Auth, aucune requete n'aboutit (401).

Traitement asynchrone : POST /api/traitements depose le fichier et met un
message dans la file « traitements » ; un declencheur de file execute le
moteur (plusieurs minutes possibles, hors de la limite de 230 s d'une requete
HTTP). host.json : batchSize 1 pour ne pas multiplier les appels a l'IGN.
"""

import json
import logging
import os

import azure.functions as func

import api
from traitements import Service, stockage_par_defaut

app = func.FunctionApp(http_auth_level=func.AuthLevel.ANONYMOUS)
_service = None


def service():
    global _service
    if _service is None:
        _service = Service(stockage_par_defaut())
    return _service


def utilisateur(req):
    nom = req.headers.get("X-MS-CLIENT-PRINCIPAL-NAME", "")
    if not nom and os.environ.get("GEOCODAGE_AUTH_DEV") == "1":   # func start en local uniquement
        nom = "developpeur@local"
    return nom.lower()


def _reponse(statut, en_tetes, corps):
    return func.HttpResponse(body=corps, status_code=statut, headers=en_tetes)


@app.route(route="{*chemin}", methods=["GET", "POST", "DELETE"])
@app.queue_output(arg_name="file", queue_name="traitements", connection="AzureWebJobsStorage")
def http_api(req: func.HttpRequest, file: func.Out[str]) -> func.HttpResponse:
    chemin = "/api/" + (req.route_params.get("chemin") or "")
    messages = []
    res = api.traiter(service(), req.method, chemin, dict(req.headers), req.get_body(), utilisateur(req),
                      mettre_en_file=lambda tid: messages.append(json.dumps({"id": tid})))
    if messages:
        file.set(messages[0])
    return _reponse(*res)


@app.queue_trigger(arg_name="msg", queue_name="traitements", connection="AzureWebJobsStorage")
def executer_traitement(msg: func.QueueMessage) -> None:
    tid = json.loads(msg.get_body().decode("utf-8"))["id"]
    logging.info("Traitement %s : debut", tid)
    etat = service().executer(tid)
    logging.info("Traitement %s : %s", tid, etat.get("statut"))


@app.timer_trigger(arg_name="minuteur", schedule="0 17 3 * * *")   # chaque nuit, 3 h 17 UTC
def purger(minuteur: func.TimerRequest) -> None:
    n = service().purger()
    logging.info("Purge : %d traitement(s) de plus de %s jours supprime(s)", n,
                 os.environ.get("GEOCODAGE_CONSERVATION_JOURS", "30"))
