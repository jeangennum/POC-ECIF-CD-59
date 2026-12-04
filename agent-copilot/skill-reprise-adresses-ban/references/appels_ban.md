# Appels BAN autorisés (identiques à ceux du script de géocodage)

L'outil **BAN Géocodage CD59** est un connecteur personnalisé vers le service public de la Géoplateforme IGN
`https://data.geopf.fr/geocodage/search` (Base Adresse Nationale). Il n'expose **que** l'opération `Rechercher`,
avec les paramètres utilisés par le script :

| Paramètre | Usage |
|---|---|
| `q` | texte recherché (3 à 200 caractères) |
| `citycode` | code INSEE de la commune (colonne `code_insee_utilise`) : filtre la recherche |
| `postcode` | code postal, si pas de code INSEE |
| `type` | `housenumber` (numéro), `street` (voie), `locality` (lieu-dit), `municipality` (commune) |
| `limit` | nombre de résultats (1 à 10) |
| `autocomplete` | `1` pour chercher par début de mot (utile pour une faute de frappe) |

## Les 2 seuls usages prévus dans le skill
1. **Trouver le bon libellé de voie** quand `voies_ban` est vide :
   `Rechercher(q=<3 à 5 premières lettres du nom>, citycode=<INSEE>, type=street, limit=10, autocomplete=1)`
   (ex. `q=GUY` → « Rue Georges Guynemer »).
2. **Contrôler une proposition douteuse** :
   `Rechercher(q="<numéro> <voie>", citycode=<INSEE>, type=housenumber, limit=3)`.
   Un résultat avec `score` ≥ 0,7 sur la même voie confirme la proposition.

Ne recopie jamais les coordonnées dans l'Excel. Pas plus de 20 appels par conversation : le serveur
refait de toute façon le contrôle BAN de chaque proposition.
