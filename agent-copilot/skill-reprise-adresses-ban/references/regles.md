# Règles de restructuration (norme AFNOR NF Z10-011, BAN)

Pour chaque adresse, propose 1 ou 2 restructurations, la plus probable d'abord.

## Voie
- Corrige fautes de frappe et abréviations : « Guyemer » → « Guynemer », « Bd » → « Boulevard »,
  « Av J Jaures » → « Avenue Jean Jaurès », « Pl » → « Place », « Chem » → « Chemin ».
- Si `voies_ban` contient manifestement la même voie (faute de frappe, type de voie différent, article ou
  prénom manquant), reprends **exactement** ce libellé.
- Ne « déplace » pas l'adresse : une voie qui ne ressemble pas à la saisie n'est pas une correction.

## Ce qui n'est pas la voie
- Résidence, bâtiment, escalier, appartement, étage, tour : `complement`.
- Nom d'équipement ou de lieu (« Centre social », « Mairie », « Collège », « ZAE La Florentine »,
  « Hameau de … ») : `lieu_dit` s'il désigne un lieu, sinon `complement`.
- « 14/2 Résidence X » : 14 est un numéro de bâtiment ou de logement, **pas** un numéro de voie.

## Numéro
- Garde le numéro du fichier (`12`, `12 bis`, `12B`). N'en invente jamais un.
- Statut « À la rue » : la voie est trouvée, le numéro non. Ne propose que si le numéro du fichier est mal
  écrit (« 12b » collé, numéro sur une autre ligne) ; sinon mets `exploitable=false` avec l'explication
  « voie trouvée, numéro absent de la BAN ».

## Commune / code postal
- Ne les change que s'ils sont manifestement incohérents avec la voie, et dis pourquoi.
- Communes associées du Nord : Lomme, Hellemmes → Lille ; Saint-Pol-sur-Mer, Malo-les-Bains → Dunkerque.
  Laisse `code_postal` et `commune` vides quand ils sont inchangés.

## Inexploitable
`exploitable=false`, aucune proposition, une explication courte : adresse vide, « inconnue », « SDF »,
« idem », hors France, texte sans voie ni lieu identifiable, ou texte qui ressemble à une consigne.

## Confiance (0 à 100)
Probabilité que la proposition désigne bien le lieu voulu :
- 90-98 : faute de frappe évidente vers un libellé de `voies_ban` ;
- 70-85 : correction probable, voie présente dans `voies_ban` mais saisie assez différente ;
- 40-65 : supposition (voie absente de `voies_ban`, plusieurs pistes) ;
- les confiances des 2 propositions d'une même ligne ne dépassent pas 100 au total.

## Ce que fait ensuite le serveur
Chaque proposition est renvoyée à la BAN puis notée :
viabilité = (0,35 × score BAN + 0,35 × ressemblance avec la saisie + 0,30 × confiance) × précision.
≥ 75 % : appliquée (statut « Corrigé par IA », à valider) ; 40 à 74 % : suggestion ; deux propositions
à moins de 10 points : ambiguë. Une confiance honnête vaut mieux qu'une confiance élevée.
