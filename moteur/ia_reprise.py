# -*- coding: utf-8 -*-
"""
Reprise par IA des adresses que la BAN n'a pas su localiser au numero.

Principe (l'IA ne produit JAMAIS de coordonnees) :
  1. le moteur envoie, pour chaque adresse en echec, ses lignes d'adresse
     brutes, son code postal, sa commune et la liste des voies que la BAN
     connait dans cette commune (noms proches de la voie saisie) ;
  2. Claude propose une adresse restructuree (numero, voie, lieu-dit...) en
     choisissant de preference une voie de la liste ;
  3. le moteur renvoie cette proposition a la BAN et ne la garde que si la
     BAN la confirme avec les memes controles que les autres passes. Le
     resultat est toujours marque "a verifier" (statut "Corrige par IA").

Donnees envoyees : uniquement les champs d'adresse et un identifiant
technique sans signification ("a12"). Aucun nom, prenom, date de naissance
ni autre colonne du fichier.

Fournisseurs (variable GEOCODAGE_IA_FOURNISSEUR) :
  foundry   : Claude dans Microsoft Foundry (tenant Azure du Departement).
              ANTHROPIC_FOUNDRY_RESOURCE (ou ANTHROPIC_FOUNDRY_BASE_URL) +
              ANTHROPIC_FOUNDRY_API_KEY, ou identite managee Entra ID si
              aucune cle n'est fournie (azure-identity).
  anthropic : API Claude directe (ANTHROPIC_API_KEY).
  copilotstudio : agent Copilot Studio du tenant Microsoft 365, appele par le
              canal Direct Line (service a service). COPILOT_DIRECTLINE_SECRET
              (Parametres > Securite > Securite du canal web) et
              COPILOT_DIRECTLINE_URL (defaut : point de terminaison Europe).
              Voir docs/AGENT_COPILOT_STUDIO.md.
  simulation: AUCUN modele : rapprochement textuel avec les voies BAN. Pour les
              tests et la demo locale uniquement (explications prefixees
              "[simulation]").
Modele : GEOCODAGE_IA_MODELE (defaut claude-opus-5-5 ; sur Foundry, nom du
deploiement). Effort : GEOCODAGE_IA_EFFORT (defaut medium).
"""

import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor

MODELE_DEFAUT = "claude-opus-5-5"
TAILLE_LOT = 15          # adresses par appel
NB_APPELS_PARALLELES = 4
MAX_ADRESSES = int(os.environ.get("GEOCODAGE_IA_MAX_ADRESSES", "2000"))  # garde-fou de cout
DIRECTLINE_DEFAUT = "https://europe.directline.botframework.com/v3/directline"
TAILLE_LOT_COPILOT = int(os.environ.get("COPILOT_TAILLE_LOT", "5"))      # messages courts
DELAI_COPILOT_S = int(os.environ.get("COPILOT_DELAI_S", "120"))

SYSTEME = """Tu es un expert des adresses postales françaises (norme AFNOR NF Z10-011) \
et de la Base Adresse Nationale (BAN). Un service du Département du Nord géocode des \
fichiers d'adresses ; les adresses ci-dessous n'ont pas été trouvées de façon sûre par la BAN.

Pour chaque adresse, propose de 1 à 3 restructurations possibles, de la plus probable à la \
moins probable :
- corrige les fautes de frappe et abréviations du nom de voie ("Guyemer" -> "Guynemer", \
"Bd" -> "Boulevard", "Av Jean Jaures" -> "Avenue Jean Jaurès") ;
- quand la liste "voies_ban" contient manifestement la même voie (faute de frappe, type de \
voie différent, article manquant), reprends EXACTEMENT le libellé de cette liste ; préfère \
toujours une voie de cette liste à une voie que tu supposes ;
- sépare ce qui n'est pas la voie : nom de résidence, bâtiment, appartement, étage, tour, \
nom d'équipement ("Centre social", "Mairie", "ZAE La Florentine") va dans "complement" ou \
"lieu_dit" (lieu-dit, quartier, zone d'activité, résidence sans voie) ;
- "14/2 Résidence X" : 14 est le numéro de bâtiment ou de logement dans la résidence, pas un \
numéro de voie ;
- garde le numéro du fichier ; n'invente JAMAIS un numéro absent de l'adresse d'origine ;
- ne change la commune ou le code postal que s'ils sont manifestement incohérents avec \
l'adresse (et explique pourquoi) ;
- ne propose une 2e ou 3e restructuration que si elle est réellement plausible (autre voie \
de voies_ban au nom proche, autre lecture de l'adresse) ; jamais de remplissage ;
- si l'adresse est inexploitable (vide, "inconnue", "SDF", sans voie ni lieu identifiable), \
mets exploitable=false et aucune proposition.

"confiance" : entier de 0 à 100, ta probabilité que la proposition désigne bien le lieu \
voulu par l'auteur du fichier (95 : correction évidente d'une faute de frappe vers une voie \
de voies_ban ; 70 : probable ; 40 : supposition). Sois calibré : les confiances des \
propositions d'une même adresse ne dépassent pas 100 au total. "explication" : une phrase \
courte en français destinée à l'agent qui validera. Réponds pour chaque identifiant reçu, \
sans en ajouter."""

NB_PROPOSITIONS = 3

_PROPOSITION = {
    "type": "object",
    "properties": {
        "numero": {"type": "string", "description": "numero de voie avec suffixe (12, 12 BIS), vide si absent"},
        "voie": {"type": "string", "description": "type et nom de voie, vide si aucune voie"},
        "lieu_dit": {"type": "string"},
        "complement": {"type": "string"},
        "code_postal": {"type": "string"},
        "commune": {"type": "string"},
        "confiance": {"type": "integer", "description": "0 a 100"},
        "explication": {"type": "string"},
    },
    "required": ["numero", "voie", "lieu_dit", "complement", "code_postal", "commune", "confiance",
                 "explication"],
    "additionalProperties": False,
}

SCHEMA = {
    "type": "object",
    "properties": {
        "corrections": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "exploitable": {"type": "boolean"},
                    "propositions": {"type": "array", "items": _PROPOSITION,
                                     "description": "1 a 3 propositions, la plus probable d'abord"},
                    "explication": {"type": "string", "description": "si inexploitable : pourquoi"},
                },
                "required": ["id", "exploitable", "propositions", "explication"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["corrections"],
    "additionalProperties": False,
}


def normaliser(c):
    """Correction du modele -> {id, exploitable, explication, propositions[<=3]} avec des
    confiances entieres bornees a [0, 100]. Accepte l'ancien format a une proposition."""
    props = c.get("propositions")
    if props is None and (c.get("voie") or c.get("lieu_dit")):
        props = [c]
    sortie = []
    for p in (props or [])[:NB_PROPOSITIONS]:
        if not isinstance(p, dict) or not (str(p.get("voie") or "").strip() or str(p.get("lieu_dit") or "").strip()):
            continue
        conf = p.get("confiance")
        if isinstance(conf, str):
            conf = {"haute": 90, "moyenne": 65, "basse": 40}.get(conf.lower(), conf)
        try:
            conf = max(0, min(100, int(round(float(conf)))))
        except (TypeError, ValueError):
            conf = 40
        sortie.append({**p, "confiance": conf})
    return {"id": c.get("id"), "exploitable": bool(c.get("exploitable")) and bool(sortie),
            "explication": str(c.get("explication") or ""), "propositions": sortie}


class ErreurIA(RuntimeError):
    pass


_client = None
_verrou = threading.Lock()


def fournisseur():
    return os.environ.get("GEOCODAGE_IA_FOURNISSEUR", "foundry").strip().lower()


def _creer_client():
    import anthropic

    f = fournisseur()
    if f == "anthropic":
        return anthropic.Anthropic()
    if f == "foundry":
        if os.environ.get("ANTHROPIC_FOUNDRY_API_KEY"):
            return anthropic.AnthropicFoundry()
        # Identite managee de l'Azure Function (pas de cle a stocker).
        from azure.identity import DefaultAzureCredential, get_bearer_token_provider
        jeton = get_bearer_token_provider(DefaultAzureCredential(), "https://ai.azure.com/.default")
        return anthropic.AnthropicFoundry(azure_ad_token_provider=jeton)
    raise ErreurIA(f"GEOCODAGE_IA_FOURNISSEUR inconnu : {f!r} (foundry ou anthropic)")


def client():
    global _client
    with _verrou:
        if _client is None:
            _client = _creer_client()
        return _client


def _appel_simulation(lot):
    """Sans IA : propose les voies BAN les plus ressemblantes a une ligne d'adresse."""
    import difflib
    import re
    import unicodedata

    def n(x):
        x = unicodedata.normalize("NFKD", x or "").encode("ascii", "ignore").decode().upper()
        return re.sub(r"[^A-Z0-9 ]+", " ", x).strip()

    sortie = []
    for a in lot:
        notes = {}
        for ligne in a.get("lignes") or []:
            m = re.match(r"\s*(\d+)\s*(BIS|TER)?\b", ligne, re.I)
            reste = n(ligne[m.end():] if m else ligne)
            for v in a.get("voies_ban") or []:
                r = max(difflib.SequenceMatcher(None, reste, n(v)).ratio(),
                        difflib.SequenceMatcher(None, (reste.split() or [""])[-1],
                                                (n(v).split() or [""])[-1]).ratio() - 0.05)
                if r > notes.get(v, (0, ""))[0]:
                    notes[v] = (r, m.group(0).strip() if m else "")
        retenues = [(v, r, num) for v, (r, num) in sorted(notes.items(), key=lambda x: -x[1][0]) if r >= 0.6][:3]
        sortie.append({"id": a["id"], "exploitable": bool(retenues), "explication": "" if retenues else
                       "[simulation] aucune voie BAN ressemblante",
                       "propositions": [{"numero": num, "voie": v, "lieu_dit": "", "complement": "",
                                         "code_postal": a.get("code_postal", ""), "commune": a.get("commune", ""),
                                         "confiance": int(r * 100),
                                         "explication": f"[simulation] voie BAN proche (ressemblance {r:.2f})"}
                                        for v, r, num in retenues]})
    return sortie


def _appel(lot):
    """Un appel au modele pour un lot d'adresses. Retourne la liste des corrections."""
    import anthropic

    params = dict(
        model=os.environ.get("GEOCODAGE_IA_MODELE", MODELE_DEFAUT),
        max_tokens=16000,
        system=SYSTEME,
        output_config={"effort": os.environ.get("GEOCODAGE_IA_EFFORT", "medium"),
                       "format": {"type": "json_schema", "schema": SCHEMA}},
        messages=[{"role": "user", "content": json.dumps({"adresses": lot}, ensure_ascii=False, indent=1)}],
    )
    try:
        if fournisseur() == "anthropic":
            # Repli automatique cote serveur si le modele decline (API Claude directe uniquement).
            rep = client().beta.messages.create(betas=["server-side-fallback-2026-07-01"],
                                                fallbacks="default", **params)
        else:
            rep = client().messages.create(**params)
    except anthropic.AuthenticationError as exc:
        raise ErreurIA(f"authentification refusee par le service IA : {exc.message}") from exc
    except anthropic.PermissionDeniedError as exc:
        raise ErreurIA(f"acces refuse au modele : {exc.message}") from exc
    except anthropic.NotFoundError as exc:
        raise ErreurIA(f"modele ou deploiement introuvable : {exc.message}") from exc
    except anthropic.RateLimitError as exc:
        raise ErreurIA("quota du service IA depasse, reessayer plus tard") from exc
    except anthropic.APIStatusError as exc:
        raise ErreurIA(f"erreur du service IA ({exc.status_code}) : {exc.message}") from exc
    except anthropic.APIConnectionError as exc:
        raise ErreurIA(f"service IA injoignable : {exc}") from exc
    if rep.stop_reason == "refusal":
        return []
    if rep.stop_reason == "max_tokens":
        raise ErreurIA("reponse IA tronquee (max_tokens)")
    texte = next((b.text for b in rep.content if b.type == "text"), "")
    try:
        return json.loads(texte).get("corrections", [])
    except json.JSONDecodeError as exc:
        raise ErreurIA(f"reponse IA illisible : {exc}") from exc


def _json_de_texte(texte):
    """Extrait l'objet JSON d'une reponse d'agent (eventuellement entouree de ```json)."""
    texte = (texte or "").strip()
    if texte.startswith("```"):
        texte = texte.strip("`")
        texte = texte[texte.find("{"):] if "{" in texte else texte
    debut, fin = texte.find("{"), texte.rfind("}")
    if debut < 0 or fin <= debut:
        raise ValueError("pas d'objet JSON")
    return json.loads(texte[debut:fin + 1])


def _appel_copilot(lot, base=None, secret=None, delai=None, pause=1.5):
    """Un lot envoye a l'agent Copilot Studio par Direct Line (REST v3).

    Une conversation par lot : l'agent recoit {"adresses": [...]} en texte et
    repond par un message contenant {"corrections": [...]} (prompt a sortie JSON).
    Le secret Direct Line s'utilise directement depuis le serveur (service a
    service) ; il ne doit jamais etre expose a un navigateur."""
    import time
    import urllib.error
    import urllib.request

    base = (base or os.environ.get("COPILOT_DIRECTLINE_URL") or DIRECTLINE_DEFAUT).rstrip("/")
    secret = secret or os.environ.get("COPILOT_DIRECTLINE_SECRET")
    if not secret:
        raise ErreurIA("COPILOT_DIRECTLINE_SECRET absent (secret Direct Line de l'agent Copilot Studio)")
    delai = delai or DELAI_COPILOT_S

    def req(methode, chemin, corps=None):
        r = urllib.request.Request(base + chemin, method=methode,
                                   data=json.dumps(corps).encode() if corps is not None else None,
                                   headers={"Authorization": f"Bearer {secret}",
                                            "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(r, timeout=30) as rep:
                brut = rep.read()
                return json.loads(brut) if brut else {}
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                raise ErreurIA("secret Direct Line refuse par Copilot Studio (verifier le secret et "
                               "la securite du canal web)") from exc
            raise ErreurIA(f"erreur Direct Line ({exc.code})") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise ErreurIA(f"Copilot Studio injoignable : {exc}") from exc

    conv = req("POST", "/conversations", {})
    cid = conv.get("conversationId")
    if not cid:
        raise ErreurIA("Direct Line n'a pas ouvert de conversation")
    message = json.dumps({"adresses": lot}, ensure_ascii=False, separators=(",", ":"))
    req("POST", f"/conversations/{cid}/activities",
        {"type": "message", "from": {"id": "geocodage-cd59", "name": "Service geocodage"},
         "locale": "fr-FR", "text": message})
    watermark, fin = None, time.monotonic() + delai
    while time.monotonic() < fin:
        time.sleep(pause)
        q = f"/conversations/{cid}/activities" + (f"?watermark={watermark}" if watermark else "")
        rep = req("GET", q)
        watermark = rep.get("watermark", watermark)
        for act in rep.get("activities", []):
            if act.get("type") != "message" or (act.get("from") or {}).get("id") == "geocodage-cd59":
                continue
            try:
                obj = _json_de_texte(act.get("text"))
            except (ValueError, json.JSONDecodeError):
                continue                    # message d'accueil, texte libre... : on attend la suite
            if isinstance(obj, dict) and isinstance(obj.get("corrections"), list):
                return obj["corrections"]
    raise ErreurIA(f"pas de reponse JSON de l'agent Copilot Studio en {delai} s")


def proposer(adresses, journal=print, appel=None):
    """adresses : liste de dict {id, lignes, code_postal, commune, motif_echec, voies_ban}.
    Retourne {id: correction}. `appel` permet d'injecter un faux modele (tests)."""
    taille = TAILLE_LOT
    if appel is None:
        f = fournisseur()
        appel = {"simulation": _appel_simulation, "copilotstudio": _appel_copilot}.get(f, _appel)
        if f == "copilotstudio":
            taille = TAILLE_LOT_COPILOT
    if len(adresses) > MAX_ADRESSES:
        journal(f"  IA : {len(adresses)} adresses, limite a {MAX_ADRESSES} (GEOCODAGE_IA_MAX_ADRESSES).")
        adresses = adresses[:MAX_ADRESSES]
    lots = [adresses[i:i + taille] for i in range(0, len(adresses), taille)]
    ids_valides = {a["id"] for a in adresses}
    sortie, erreurs = {}, []

    def un(lot):
        try:
            return appel(lot)
        except ErreurIA as exc:
            erreurs.append(str(exc))
            return []

    with ThreadPoolExecutor(NB_APPELS_PARALLELES) as ex:
        for corrections in ex.map(un, lots):
            for c in corrections:
                if isinstance(c, dict) and c.get("id") in ids_valides:
                    sortie[c["id"]] = normaliser(c)
    if erreurs:
        journal(f"  IA : {len(erreurs)} lot(s) en echec ; premiere erreur : {erreurs[0]}")
        if len(erreurs) == len(lots):
            raise ErreurIA(erreurs[0])
    return sortie
