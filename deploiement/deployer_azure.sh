#!/usr/bin/env bash
# =============================================================================
#  Deploiement Azure du service de geocodage BAN (POC ECIF CD59)
#  A lancer dans Azure Cloud Shell (bash) ou un terminal avec Azure CLI >= 2.60.
#  Chaque etape est rejouable. Renseigner les variables ci-dessous d'abord.
# =============================================================================
set -euo pipefail

# ---------- Variables a adapter ----------------------------------------------
SUBSCRIPTION="<id-ou-nom-de-l-abonnement>"
LOCATION="francecentral"              # region de la Function App et du stockage
RG="rg-geocodage-ban"
STORAGE="stgeocodageban$RANDOM"       # 3-24 minuscules/chiffres, unique dans Azure
APP="func-geocodage-ban-cd59"         # unique : <APP>.azurewebsites.net
SHAREPOINT_ORIGIN="https://<tenant>.sharepoint.com"
QPV_GEOJSON=""                        # ex. ./qpv_2024.geojson (vide = pas d'option QPV)

# IA (Claude dans Microsoft Foundry). FOUNDRY_ACTIVE=0 pour deployer sans IA.
FOUNDRY_ACTIVE=1
FOUNDRY="foundry-geocodage-cd59"      # nom de la ressource Foundry (= sous-domaine)
FOUNDRY_LOCATION="swedencentral"      # region proposant Claude (verifier dans le catalogue)
CLAUDE_DEPLOIEMENT="claude-opus-5-5"  # nom du deploiement = valeur GEOCODAGE_IA_MODELE
CLAUDE_MODELE="claude-opus-5-5"
CLAUDE_VERSION=""                     # vide = le script liste les versions et s'arrete
CLAUDE_CAPACITE=25                    # milliers de tokens / minute
CLAUDE_ORGANISATION="Departement du Nord"
CLAUDE_PAYS="FR"
CLAUDE_SECTEUR="<secteur>"            # valeurs : az cognitiveservices account deployment create --help
# -----------------------------------------------------------------------------

ICI="$(cd "$(dirname "$0")" && pwd)"
uuid() { uuidgen 2>/dev/null || python3 -c "import uuid; print(uuid.uuid4())"; }

echo "== 0. Connexion et extensions"
az account set --subscription "$SUBSCRIPTION"
az extension add --name authV2 --upgrade --only-show-errors
TENANT=$(az account show --query tenantId -o tsv)
az provider register --namespace Microsoft.Web --wait
az provider register --namespace Microsoft.CognitiveServices --wait

echo "== 1. Groupe de ressources et stockage"
az group create -n "$RG" -l "$LOCATION" -o none
az storage account create -n "$STORAGE" -g "$RG" -l "$LOCATION" --sku Standard_LRS \
  --kind StorageV2 --min-tls-version TLS1_2 --allow-blob-public-access false -o none

echo "== 2. Function App (Flex Consumption, Python 3.12) + identite managee"
az functionapp create -g "$RG" -n "$APP" --storage-account "$STORAGE" \
  --flexconsumption-location "$LOCATION" --runtime python --runtime-version 3.12 \
  --instance-memory 2048 --https-only true -o none
PRINCIPAL=$(az functionapp identity assign -g "$RG" -n "$APP" --query principalId -o tsv)

echo "== 3. Application Entra ID 'geocodage-ban-api' (portee user_impersonation)"
API_APP=$(az ad app list --display-name geocodage-ban-api --query "[0].appId" -o tsv)
if [ -z "$API_APP" ]; then
  API_APP=$(az ad app create --display-name geocodage-ban-api --sign-in-audience AzureADMyOrg --query appId -o tsv)
fi
API_OBJ=$(az ad app show --id "$API_APP" --query id -o tsv)
SCOPE_ID=$(az ad app show --id "$API_APP" --query "api.oauth2PermissionScopes[?value=='user_impersonation'].id | [0]" -o tsv)
[ -z "$SCOPE_ID" ] && SCOPE_ID=$(uuid)
az rest --method PATCH --uri "https://graph.microsoft.com/v1.0/applications/$API_OBJ" \
  --headers "Content-Type=application/json" --body "{
  \"identifierUris\": [\"api://$API_APP\"],
  \"api\": { \"requestedAccessTokenVersion\": 2, \"oauth2PermissionScopes\": [{
    \"id\": \"$SCOPE_ID\", \"value\": \"user_impersonation\", \"type\": \"User\", \"isEnabled\": true,
    \"adminConsentDisplayName\": \"Utiliser le service de geocodage\",
    \"adminConsentDescription\": \"Permet a la web part SharePoint d'appeler le service de geocodage au nom de l'agent.\",
    \"userConsentDisplayName\": \"Utiliser le service de geocodage\",
    \"userConsentDescription\": \"Permet d'appeler le service de geocodage en votre nom.\" }]}}"
# Pre-autorise le client SharePoint (SharePoint Online Web Client Extensibility)
az rest --method PATCH --uri "https://graph.microsoft.com/v1.0/applications/$API_OBJ" \
  --headers "Content-Type=application/json" --body "{
  \"api\": { \"preAuthorizedApplications\": [{
    \"appId\": \"08e18876-6177-487e-b8b5-cf950c1e598c\", \"delegatedPermissionIds\": [\"$SCOPE_ID\"] }]}}"
az ad sp show --id "$API_APP" -o none 2>/dev/null || az ad sp create --id "$API_APP" -o none

echo "== 4. Authentification App Service (Easy Auth) : jetons Entra obligatoires"
az webapp auth microsoft update -g "$RG" -n "$APP" --client-id "$API_APP" \
  --issuer "https://login.microsoftonline.com/$TENANT/v2.0" \
  --allowed-audiences "api://$API_APP" "$API_APP" --yes -o none
az webapp auth update -g "$RG" -n "$APP" --enabled true --action Return401 --require-https true -o none

echo "== 5. CORS pour SharePoint"
az functionapp cors add -g "$RG" -n "$APP" --allowed-origins "$SHAREPOINT_ORIGIN" -o none

echo "== 6. Microsoft Foundry + deploiement de Claude"
if [ "$FOUNDRY_ACTIVE" = "1" ]; then
  az cognitiveservices account show -n "$FOUNDRY" -g "$RG" -o none 2>/dev/null || \
    az cognitiveservices account create -n "$FOUNDRY" -g "$RG" -l "$FOUNDRY_LOCATION" \
      --kind AIServices --sku S0 --custom-domain "$FOUNDRY" --yes -o none
  if [ -z "$CLAUDE_VERSION" ]; then
    echo "Modeles Anthropic disponibles (renseigner CLAUDE_MODELE / CLAUDE_VERSION puis relancer) :"
    az cognitiveservices account list-models -n "$FOUNDRY" -g "$RG" \
      --query "[?format=='Anthropic'].{modele:name, version:version}" -o table
    exit 0
  fi
  az cognitiveservices account deployment show -n "$FOUNDRY" -g "$RG" --deployment-name "$CLAUDE_DEPLOIEMENT" -o none 2>/dev/null || \
    az cognitiveservices account deployment create -n "$FOUNDRY" -g "$RG" \
      --deployment-name "$CLAUDE_DEPLOIEMENT" --model-format Anthropic \
      --model-name "$CLAUDE_MODELE" --model-version "$CLAUDE_VERSION" \
      --sku-name GlobalStandard --sku-capacity "$CLAUDE_CAPACITE" \
      --organization-name "$CLAUDE_ORGANISATION" --country "$CLAUDE_PAYS" --industry "$CLAUDE_SECTEUR" -o none
  FOUNDRY_ID=$(az cognitiveservices account show -n "$FOUNDRY" -g "$RG" --query id -o tsv)
  az role assignment create --assignee-object-id "$PRINCIPAL" --assignee-principal-type ServicePrincipal \
    --role "Cognitive Services User" --scope "$FOUNDRY_ID" -o none
  IA_FOURNISSEUR="foundry"
else
  IA_FOURNISSEUR="aucun"
fi

echo "== 7. Parametres de l'application"
az functionapp config appsettings set -g "$RG" -n "$APP" -o none --settings \
  GEOCODAGE_STOCKAGE=blob \
  GEOCODAGE_CONSERVATION_JOURS=30 \
  GEOCODAGE_REQ_PAR_SECONDE=12 \
  GEOCODAGE_TAILLE_MAX_MO=50 \
  GEOCODAGE_IA_FOURNISSEUR="$IA_FOURNISSEUR" \
  GEOCODAGE_IA_MODELE="$CLAUDE_DEPLOIEMENT" \
  GEOCODAGE_IA_EFFORT=medium \
  ANTHROPIC_FOUNDRY_RESOURCE="$FOUNDRY" \
  ${QPV_GEOJSON:+GEOCODAGE_QPV_GEOJSON=referentiels/qpv_2024.geojson}

echo "== 8. Package et deploiement du code (build distant)"
bash "$ICI/preparer_package.sh" ${QPV_GEOJSON:+"$QPV_GEOJSON"}
az functionapp deployment source config-zip -g "$RG" -n "$APP" \
  --src "$ICI/../dist/backend.zip" --build-remote true -o none

echo "== 9. Verification"
az functionapp function list -g "$RG" -n "$APP" --query "[].name" -o tsv
CODE=$(curl -s -o /dev/null -w "%{http_code}" "https://$APP.azurewebsites.net/api/traitements")
echo "Appel sans jeton -> HTTP $CODE (401 attendu : l'API est bien protegee)"

cat <<FIN

==================================================================
 Termine. A reporter dans le volet de la web part SharePoint :
   URL du service      : https://$APP.azurewebsites.net
   Ressource Entra ID  : api://$API_APP
 Puis, dans le centre d'administration SharePoint :
   Avance > Acces aux API > approuver 'geocodage-ban-api / user_impersonation'
==================================================================
FIN
