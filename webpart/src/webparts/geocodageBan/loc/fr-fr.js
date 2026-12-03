define([], function() {
  return {
    "PropertyPaneDescription": "Géocodage BAN d'un fichier Excel d'adresses, avec reprise par IA et croisement QPV.",
    "GroupeService": "Service de géocodage",
    "GroupeOptions": "Options proposées aux agents",
    "UrlApiLabel": "Adresse du service (Azure Function)",
    "UrlApiDescription": "Ex. https://geocodage-cd59.azurewebsites.net",
    "RessourceApiLabel": "Identifiant de l'application Entra ID du service",
    "RessourceApiDescription": "URI d'ID d'application, ex. api://<id-client> (voir docs/DEPLOIEMENT.md)",
    "DossierLabel": "Bibliothèque des résultats (facultatif)",
    "DossierDescription": "Chemin relatif au serveur, ex. /sites/sig/Documents partages/Geocodage",
    "IaLabel": "Proposer la reprise par IA",
    "QpvLabel": "Proposer le croisement QPV"
  };
});
