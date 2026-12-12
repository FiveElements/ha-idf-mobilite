# Configuration

## Clé API

| Champ | Rôle |
| --- | --- |
| Clé API | Jeton PRIM. Envoyé uniquement dans l'en-tête `apikey`, jamais dans une URL. |

La clé se change sans perdre les arrêts : menu ⋮ de l'entrée → **Reconfigurer**.
Si PRIM la refuse en cours de route (`stop-monitoring` en 401/403), Home
Assistant ouvre une **ré-authentification**. Une clé déjà utilisée par une autre
entrée est refusée.

## Ajouter un arrêt

Bouton **Ajouter un arrêt** sur la page de l'intégration.

1. **Recherche** : nom d'arrêt ou de gare (« Gare de Lyon »), ou identifiant :
   - `IDFM:12345` → quai `STIF:StopPoint:Q:12345:` ;
   - `IDFM:monomodalStopPlace:45102` → zone d'arrêt `STIF:StopArea:SP:45102:` ;
   - `STIF:StopPoint:Q:12345:` ou `STIF:StopArea:SP:45102:` tels quels (tout
     autre `STIF:…` est refusé) ;
   - la casse des préfixes est indifférente.

   Pour un identifiant, un premier appel `stop-monitoring` liste les lignes qui
   y passent : elles sont proposées dans le filtre et leurs messages suivis.
2. **Choix** de l'arrêt parmi les résultats (nom, commune, modes, lignes).
3. **Réglages** :

| Champ | Rôle |
| --- | --- |
| Nom affiché | Nom de l'appareil et préfixe des entités. |
| Quais (directions) | Proposé quand l'arrêt a plusieurs quais. Sans sélection, tous sont suivis. |
| Lignes à afficher | Filtre ; sans sélection, toutes les lignes de l'arrêt. Les messages trafic suivent ce filtre. |
| Nombre de départs | Départs conservés dans l'attribut `departures` (1 à 30). |

Un arrêt dont un quai est déjà suivi par un autre arrêt est refusé : ce quai
serait interrogé deux fois.

Un arrêt se modifie (nom, lignes, nombre de départs) par **Reconfigurer** sur sa
sous-entrée, et se supprime de la même façon : son appareil part avec lui.

## Options

| Option | Défaut | Plage | Effet |
| --- | --- | --- | --- |
| Départs | 60 s | 30–900 s | Un appel `stop-monitoring` **par quai** et par relevé, quand le prochain départ est proche. |
| Messages trafic | 300 s | 120–3600 s | Un seul téléchargement de l'info trafic **de tout le réseau**, partagé par tous les arrêts. |
| Interrogation adaptative | activée | | Relève moins souvent un quai dont le prochain départ est loin (5 min au-delà de 20 min, 15 min au-delà d'une heure ou sans départ). |

Les quotas PRIM sont lus dans les réponses : les capteurs de l'appareil « API
PRIM » montrent ce qu'il reste, et une réparation prévient quand le quota ne
tiendra pas la journée. Sans interrogation adaptative, multipliez le nombre de
quais par le nombre de relevés quotidiens (1 440 à 60 s) pour vérifier qu'il
tient.

## Piloter les relevés par automatisation

Menu ⋮ de l'entrée → *Options système* → décocher **Activer l'interrogation**
arrête tous les relevés automatiques (l'attribut `polling` passe à `false`).
Une automatisation décide alors quand relever, par exemple seulement le matin
en semaine (voir les [exemples](exemples.md#releves-a-la-demande)) :

- `homeassistant.update_entity` sur une entité d'arrêt relève tous les quais ;
- sur « Messages trafic » ou « Perturbation », il relève l'info trafic.

Le prochain départ et les minutes restantes continuent d'être recalculés chaque
minute à partir du dernier relevé.
