# Géocodage BAN — web part SharePoint (POC ECIF, CD59)

Un agent dépose un fichier Excel d'adresses dans une page SharePoint. Le service :

1. analyse le fichier et détecte les colonnes (adresse, code postal, INSEE, commune) ;
2. géocode sur la BAN (Géoplateforme IGN, 25 req/s maximum) avec le moteur `Script_Ecif_Gennum` ;
3. reprend par IA (Claude via Microsoft Foundry) les adresses non trouvées. **Toute correction est revérifiée par la BAN** et marquée « Corrigé par IA » pour validation par un agent ;
4. croise, en option, les résultats avec les QPV (dans le QPV, à moins de 500 m, hors QPV) ;
5. restitue les statistiques et les fichiers à télécharger : Excel, CSV Lambert 93 pour le SIG et GeoJSON.

Captures : `docs/captures/`. Package SharePoint : `livrables/geocodage-ban.sppkg`.

## Organisation du dépôt

| Dossier | Contenu |
|---|---|
| `moteur/` | script de géocodage (`geocodage_ban.py`), reprise IA (`ia_reprise.py`), croisement QPV (`qpv.py`) |
| `backend/` | API Azure Functions (Python) : dépôt, file d'attente, suivi, téléchargements, purge à 30 jours |
| `webpart/` | web part SPFx 1.24 (React, Fluent UI) et harnais local `webpart/harnais/` |
| `tests/` | tests du moteur et du backend (`pytest` ; `-m "not reseau"` pour ne pas appeler l'IGN) |

## Essai en local (sans Azure ni SharePoint)

```bash
cd webpart && npm install && npm run harnais && cd ..
GEOCODAGE_IA_FOURNISSEUR=simulation GEOCODAGE_QPV_GEOJSON=tests/donnees/qpv_2015_nord_test.geojson \
  python backend/serveur_local.py --statique webpart/harnais
```

Ouvrir ensuite <http://127.0.0.1:7071/>.

## Déploiement

Tout le déploiement Azure est scripté : renseigner les variables en tête de `deploiement/deployer_azure.sh`, puis lancer `bash deploiement/deployer_azure.sh` (Azure Cloud Shell conseillé). Détail des étapes :

1. **Inscription d'application Entra ID** « geocodage-ban-api » :
   - dans *Exposer une API*, ajouter la portée `user_impersonation` ;
   - autoriser l'application cliente *SharePoint Online Web Client Extensibility*.
2. **Function App** : Python 3.11+, plan *Flex Consumption*.
   - Copier `moteur/` à côté de `backend/` dans le package, ou renseigner `GEOCODAGE_MOTEUR`.
   - Activer l'*authentification App Service* (Entra ID, application de l'étape 1, requêtes non authentifiées refusées).
   - Dans *CORS*, autoriser `https://<tenant>.sharepoint.com`.
   - Identité managée avec deux rôles : *Storage Blob Data Contributor* et *Cognitive Services User* sur la ressource Foundry.
   - Paramètres : voir `backend/local.settings.sample.json` (`GEOCODAGE_STOCKAGE=blob`, `GEOCODAGE_STORAGE_ACCOUNT_URL`, `ANTHROPIC_FOUNDRY_RESOURCE`, `GEOCODAGE_QPV_GEOJSON` avec le fichier des QPV 2024).
3. **SharePoint** :
   - déposer `livrables/geocodage-ban.sppkg` dans le catalogue d'applications ;
   - dans *Centre d'administration SharePoint → Avancé → Accès aux API*, approuver la demande `geocodage-ban-api / user_impersonation` ;
   - ajouter la web part « Géocodage BAN » à une page, puis renseigner dans son volet l'URL de la Function App, la ressource `geocodage-ban-api` et, en option, la bibliothèque de dépôt des résultats.

## Données personnelles (RGPD)

- Seuls les champs d'adresse sont envoyés à l'IA, jamais les noms ni les identifiants.
- Le fichier source est supprimé dès la fin du traitement et les résultats sont purgés après 30 jours.
- Chaque agent ne voit que ses propres traitements.
- Pour les fichiers nominatifs (bénéficiaires du RSA par exemple), faire valider le traitement par le DPO et l'inscrire au registre avant la mise en production.

## Limites du POC

- L'IA a été testée en mode `simulation`, faute de clé Foundry dans l'environnement de développement. Il faut la valider sur un vrai modèle.
- Les tests QPV utilisent les contours 2015. En production, il faut fournir les QPV 2024.
