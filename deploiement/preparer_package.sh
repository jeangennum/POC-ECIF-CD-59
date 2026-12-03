#!/usr/bin/env bash
# Assemble le package de la Function App : backend + moteur + referentiel QPV.
#   bash deploiement/preparer_package.sh [chemin/vers/qpv_2024.geojson]
# Produit dist/backend.zip (a deployer avec --build-remote true).
set -euo pipefail
RACINE="$(cd "$(dirname "$0")/.." && pwd)"
DIST="$RACINE/dist/backend"
rm -rf "$RACINE/dist" && mkdir -p "$DIST/referentiels"
cp "$RACINE"/backend/{function_app.py,api.py,traitements.py,host.json,requirements.txt} "$DIST/"
cp -r "$RACINE/moteur" "$DIST/moteur"
find "$DIST" -name "__pycache__" -prune -exec rm -rf {} +
chmod -R a+rX "$DIST"   # lisible par le compte d'execution d'Azure Functions
if [ "${1:-}" != "" ]; then
  cp "$1" "$DIST/referentiels/qpv_2024.geojson"
  echo "Referentiel QPV inclus : $1"
else
  echo "Pas de referentiel QPV fourni : l'option QPV sera indisponible."
fi
(cd "$DIST" && python3 -c "import shutil; shutil.make_archive('../backend', 'zip', '.')")
echo "Package pret : $RACINE/dist/backend.zip"
