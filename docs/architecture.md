# Architecture

| Module | Rôle |
| --- | --- |
| `api.py` | `PrimClient` (clé dans l'en-tête, redirections refusées) et `OpenDataClient` (référentiels sans clé). Aucun import Home Assistant ; session injectée. |
| `parser.py` | Lecture défensive des réponses SIRI Lite et Navitia. Aucun import Home Assistant ; fuzzé par `fuzz/fuzz_parser.py`. |
| `coordinator.py` | Un coordinateur par entrée : départs de tous les quais, référentiel des lignes (24 h), messages (intervalle propre, repli Navitia). |
| `entity.py` | Un appareil de service par sous-entrée d'arrêt. |
| `sensor.py`, `binary_sensor.py` | Les quatre entités d'un arrêt. |
| `config_flow.py` | Clé, ré-authentification, reconfiguration, options, sous-entrées d'arrêt. |
| `diagnostics.py` | Diagnostics, clé masquée. |

```mermaid
flowchart LR
  PRIM[(PRIM)] -->|stop-monitoring| C[Coordinateur]
  PRIM -->|general-message / line_reports| C
  OD[(Open data IDFM)] -->|referentiel-des-lignes| C
  C --> S1[Prochain départ]
  C --> S2[Minutes avant départ]
  C --> S3[Messages trafic]
  C --> B[Perturbation]
  S1 --> Cards[Cartes Lovelace]
```
