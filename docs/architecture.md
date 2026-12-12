# Architecture

| Module | Rôle |
| --- | --- |
| `api.py` | `PrimClient` (clé dans l'en-tête, redirections refusées), `QuotaTracker` (en-têtes `x-ratelimit-*`, débit limité et blocage par API) et `OpenDataClient` (référentiels sans clé). Aucun import Home Assistant ; session injectée. |
| `parser.py` | Lecture défensive des réponses SIRI Lite, Navitia et du flux `disruptions_bulk`. Aucun import Home Assistant ; fuzzé par `fuzz/fuzz_parser.py`. |
| `board.py` | Calculs du tableau sans requête : départ passé, prochain départ, statut, état du trafic. |
| `feed.py` | Le flux d'info trafic du réseau, un seul pour toute l'instance, décodé hors de la boucle d'événements. |
| `coordinator.py` | Deux coordinateurs par entrée : départs (quais dus, intervalle adaptatif, recalcul chaque minute, référentiel des lignes 24 h) et messages (flux réseau, repli Navitia). |
| `issues.py` | Réparations « quota bientôt épuisé » et « quota épuisé ». |
| `entity.py` | Un appareil de service par sous-entrée d'arrêt, et l'appareil « API PRIM ». |
| `sensor.py`, `binary_sensor.py` | Les entités d'un arrêt et les capteurs de quota. |
| `config_flow.py` | Clé, ré-authentification, reconfiguration, options, sous-entrées d'arrêt. |
| `diagnostics.py` | Diagnostics, clé et coordonnées masquées. |

```mermaid
flowchart LR
  PRIM[(PRIM)] -->|stop-monitoring| D[Coordinateur départs]
  PRIM -->|disruptions_bulk| F[Flux réseau]
  PRIM -.->|line_reports, repli| M
  F --> M[Coordinateur messages]
  OD[(Open data IDFM)] -->|referentiel-des-lignes| D
  M --> D
  D --> S1[Prochain départ]
  D --> S2[Minutes, retard, statut]
  M --> S3[Messages trafic, perturbation]
  S1 --> Cards[Cartes Lovelace]
```

Toutes les requêtes PRIM passent par le `QuotaTracker` de l'entrée : un seau à
jetons par API espace les requêtes (jamais de rafale), et une réponse 429 ne
bloque que l'API qui l'a reçue.
