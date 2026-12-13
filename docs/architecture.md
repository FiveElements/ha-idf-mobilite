# Architecture

| Module | Rôle |
| --- | --- |
| `api.py` | `PrimClient` (clé dans l'en-tête, redirections refusées), `QuotaTracker` (en-têtes `x-ratelimit-*`, débit limité et blocage par API) et `OpenDataClient` (référentiels sans clé). Aucun import Home Assistant ; session injectée. |
| `parser.py` | Lecture défensive des réponses SIRI Lite, Navitia et du flux `disruptions_bulk`. Aucun import Home Assistant ; fuzzé par `fuzz/fuzz_parser.py`. |
| `board.py` | Calculs du tableau sans requête : départ passé, prochain départ, statut, état du trafic. |
| `walk.py` | Marche sans requête : distance (haversine × détour), temps, heure de départ conseillée, prochain départ atteignable. Aucun import Home Assistant ; ne journalise rien. |
| `events.py` | Détection des événements d'un arrêt par comparaison avec l'évaluation précédente (perturbations, suppressions, retards, départ à pied) ; un passage est reconnu par sa course et son heure théorique, sinon rapproché à 3 min près. Ce qui a été annoncé s'enregistre et se relit (7 jours au plus). Aucun import Home Assistant. |
| `feed.py` | Le flux d'info trafic du réseau, un seul pour toute l'instance, décodé hors de la boucle d'événements. |
| `collector.py` | Collecte intelligente sans requête : niveau de chaque arrêt d'après ses signaux, intervalle de chaque quai (mode, interrogation adaptative, ±10 %), plan d'un réveil (4 relevés au plus), dégradation selon le quota, compteurs du jour, sauvegarde des tableaux. Aucun import Home Assistant. |
| `habits.py` | Habitudes par quart d'heure de la semaine (décroissance 28 jours), rien d'autre que des indices, des poids et des dates. Aucun import Home Assistant. |
| `demand.py` | Signaux de la maison : entités de demande, zones de présence, automatisations qui lisent un arrêt, surveillance (`watch`), apprentissage des habitudes, réparation proposée aux entrées en interrogation désactivée. |
| `sync.py` | Synchronisation situationnelle : mode (`off`, `on`, `timed`), heure de fin et durée enregistrés aussitôt et lus avant le premier relevé, minuterie de fin, reprise (relevé des arrêts actifs, info trafic relue). Désactivée : aucune requête PRIM ni open data. |
| `repairs.py` | Correction de la réparation « collecte intelligente » : désactiver la synchronisation, ou choisir un mode et une zone de présence ; l'interrogation est réactivée. |
| `coordinator.py` | Deux coordinateurs par entrée : départs (exécute le plan du collecteur, recalcul chaque minute, tableaux restaurés au démarrage, référentiel des lignes 24 h, enregistré avec la position des quais trouvée, annonces des événements enregistrées dans `.storage/idf_mobilite.<entrée>.events`) et messages (flux réseau à l'intervalle du niveau le plus haut, repli Navitia). |
| `issues.py` | Réparation « quota bientôt épuisé » (quota du jour épuisé compris, avec un avertissement unique dans le journal). |
| `entity.py` | Un appareil de service par sous-entrée d'arrêt (identifiant de modèle `stop`), et l'appareil « API PRIM » (`api`, suffixé du titre de l'entrée quand il y a plusieurs clés). |
| `sensor.py`, `binary_sensor.py`, `event.py`, `switch.py` | Les entités d'un arrêt (dont l'entité d'événements et l'interrupteur d'interrogation) et les capteurs de quota. |
| `select.py`, `number.py`, `button.py` | Les entités de synchronisation de l'appareil « API PRIM » (avec le capteur « Fin de synchronisation »). |
| `services.py` | Actions `get_departures` (depuis le cache), `refresh` (délai minimal, pause de quota, par arrêt, erreur en cas d'échec), `watch`, `reset_learning` (administrateurs), `activate` et `deactivate`. |
| `config_flow.py` | Clé, ré-authentification, reconfiguration, options (dont le mode de collecte), sous-entrées d'arrêt (dont les sections « Trajet à pied » et « Collecte intelligente », et le remplacement d'une zone muette par ses quais). |
| `diagnostics.py` | Diagnostics, clé, coordonnées, distance à pied et zones de présence masquées ; entités de demande comptées, pas nommées. |

```mermaid
flowchart LR
  PRIM[(PRIM)] -->|stop-monitoring| D[Coordinateur départs]
  PRIM -->|disruptions_bulk| F[Flux réseau]
  PRIM -.->|line_reports, repli| M
  F --> M[Coordinateur messages]
  OD[(Open data IDFM)] -->|referentiel-des-lignes, arrets-lignes| D
  H[Signaux de la maison] --> C[Collecteur]
  SY[Synchronisation] -->|off : aucune requête| C
  SY --> F
  C -->|plan| D
  M --> D
  D --> S1[Prochain départ]
  D --> S2[Minutes, retard, statut, marche]
  D --> E[Événements]
  E --> BP[Blueprints]
  M --> S3[Messages trafic, perturbation]
  S1 --> Cards[Cartes Lovelace]
```

Toutes les requêtes PRIM passent par le `QuotaTracker` de l'entrée : un seau à
jetons par API espace les requêtes (jamais de rafale), et une réponse 429 ne
bloque que l'API qui l'a reçue. Synchronisation désactivée, aucune requête ne
part : ni plan de relevé, ni flux réseau pour cette entrée, ni open data.
