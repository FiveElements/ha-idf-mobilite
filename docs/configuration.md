# Configuration

## Clé API

| Champ | Rôle |
| --- | --- |
| Clé API | Jeton PRIM. Envoyé uniquement dans l'en-tête `apikey`, jamais dans une URL. |

La clé se change sans perdre les arrêts : menu ⋮ de l'entrée → **Reconfigurer**.
Si PRIM la refuse en cours de route, Home Assistant ouvre une
**ré-authentification**.

## Ajouter un arrêt

Bouton **Ajouter un arrêt** sur la page de l'intégration.

1. **Recherche** : nom d'arrêt ou de gare (« Gare de Lyon »), ou identifiant :
   - `IDFM:12345` → quai `STIF:StopPoint:Q:12345:` ;
   - `IDFM:monomodalStopPlace:45102` → zone d'arrêt `STIF:StopArea:SP:45102:` ;
   - `STIF:…` tel quel.
2. **Choix** de l'arrêt parmi les résultats (nom, commune, modes, lignes).
3. **Réglages** :

| Champ | Rôle |
| --- | --- |
| Nom affiché | Nom de l'appareil et préfixe des entités. |
| Quais (directions) | Proposé quand l'arrêt a plusieurs quais. Sans sélection, tous sont suivis. |
| Lignes à afficher | Filtre ; sans sélection, toutes les lignes de l'arrêt. Les messages trafic suivent ce filtre. |
| Nombre de départs | Départs conservés dans l'attribut `departures` (1 à 30). |

Un arrêt se modifie (nom, lignes, nombre de départs) par **Reconfigurer** sur sa
sous-entrée, et se supprime de la même façon : son appareil part avec lui.

## Options

| Option | Défaut | Plage | Effet |
| --- | --- | --- | --- |
| Départs | 60 s | 30–900 s | Un appel `stop-monitoring` **par quai** et par relevé. |
| Messages trafic | 300 s | 120–3600 s | Un appel `general-message` **par ligne suivie**. |

Les quotas PRIM sont affichés sur votre espace du portail : multipliez le nombre
de quais par le nombre de relevés quotidiens (1 440 à 60 s) pour vérifier qu'ils
tiennent.
