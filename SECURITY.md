# Politique de sécurité

## Versions prises en charge

Seule la dernière version publiée reçoit des correctifs. HACS la propose en
mise à jour dès qu'elle est étiquetée.

## Signaler une vulnérabilité

Merci de passer par le
[signalement privé de GitHub](https://github.com/FiveElements/ha-idf-mobilite/security/advisories/new),
pas par une issue publique.

Un accusé de réception est envoyé sous une semaine. Une fois le correctif
publié, l'avis est rendu public avec mention de l'auteur, sauf demande
contraire.

## Périmètre

L'intégration stocke une clé API PRIM par entrée et ne parle qu'à
`prim.iledefrance-mobilites.fr` (avec la clé) et à
`data.iledefrance-mobilites.fr` (sans clé). Sont dans le périmètre : tout ce
qui laisse fuir la clé (journaux, diagnostics, exceptions, URL), l'envoie à un
autre hôte que PRIM, ou permet à une saisie du flux de configuration de
modifier une requête open data au-delà du texte recherché. Les problèmes de
PRIM lui-même relèvent d'Île-de-France Mobilités.
