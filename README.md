# Île-de-France Mobilités (PRIM) pour Home Assistant

Prochains passages en temps réel, messages trafic et perturbations des
transports d'Île-de-France (bus, tram, métro, RER, Transilien) dans Home
Assistant, à partir de l'API [PRIM](https://prim.iledefrance-mobilites.fr)
d'Île-de-France Mobilités.

[![Version](https://img.shields.io/github/v/release/FiveElements/ha-idf-mobilite?label=version)](https://github.com/FiveElements/ha-idf-mobilite/releases/latest)
[![Home Assistant](https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fraw.githubusercontent.com%2FFiveElements%2Fha-idf-mobilite%2Fmain%2Fhacs.json&query=%24.homeassistant&prefix=%E2%89%A5%20&label=Home%20Assistant&logo=homeassistant&color=41BDF5)](https://www.home-assistant.io/)
[![Validate](https://github.com/FiveElements/ha-idf-mobilite/actions/workflows/validate.yml/badge.svg)](https://github.com/FiveElements/ha-idf-mobilite/actions/workflows/validate.yml)
[![CodeQL](https://github.com/FiveElements/ha-idf-mobilite/actions/workflows/codeql.yml/badge.svg)](https://github.com/FiveElements/ha-idf-mobilite/actions/workflows/codeql.yml)
[![CI](https://github.com/FiveElements/ha-idf-mobilite/actions/workflows/ci.yml/badge.svg)](https://github.com/FiveElements/ha-idf-mobilite/actions/workflows/ci.yml)
[![Docs](https://img.shields.io/badge/docs-Material_for_MkDocs-526CFE?logo=materialformkdocs)](https://fiveelements.github.io/ha-idf-mobilite/)
[![Coverage](https://img.shields.io/badge/coverage-%E2%89%A595%25-brightgreen?logo=pytest)](https://github.com/FiveElements/ha-idf-mobilite/actions/workflows/ci.yml)
[![Dependabot](https://img.shields.io/badge/dependabot-enabled-025E8C?logo=dependabot)](https://github.com/FiveElements/ha-idf-mobilite/blob/main/.github/dependabot.yml)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/FiveElements/ha-idf-mobilite/badge)](https://scorecard.dev/viewer/?uri=github.com/FiveElements/ha-idf-mobilite)
[![License](https://img.shields.io/github/license/FiveElements/ha-idf-mobilite)](LICENSE)

L'intégration remplace les capteurs `rest` écrits à la main : tout se configure
depuis l'interface, un arrêt par sous-entrée ; un coordinateur relève les départs
de tous les arrêts et l'info trafic de tout le réseau tient en une seule requête.

## Fonctionnalités

- **Recherche d'arrêt par nom** dans l'open data IDFM (ou saisie d'un identifiant
  `IDFM:…` / `STIF:…`), choix des quais (directions) et des lignes.
- **Un appareil par arrêt** :

| Entité | État | Attributs utiles |
| --- | --- | --- |
| `sensor.<arrêt>_prochain_depart` | horodatage du prochain départ non supprimé | `departures`, `messages`, `lines`, `traffic_status`, `last_update`, `errors` |
| `sensor.<arrêt>_minutes_avant_depart` | minutes entières avant ce départ | `line`, `destination`, `platform`, `delay` |
| `sensor.<arrêt>_messages_trafic` | nombre de messages en cours | `messages` |
| `sensor.<arrêt>_retard_du_prochain_depart` | retard en minutes du prochain départ | |
| `sensor.<arrêt>_statut_du_prochain_depart` | `on_time`, `delayed`, `early`, `at_stop`, `theoretical` | `cancelled_count` |
| `sensor.<arrêt>_etat_du_trafic` | `ok`, `info`, `warn`, `stop` | `lines` |
| `binary_sensor.<arrêt>_perturbation` | `on` si une perturbation touche une ligne de l'arrêt | `lines`, `titles`, `categories` |
| `sensor.<arrêt>_dernier_releve` (diagnostic) | heure du plus ancien relevé affiché | `errors` |
| `sensor.<arrêt>_distance_a_pied` | distance à pied jusqu'au quai le plus proche (m, arrondie à 10 m) | `source` |
| `sensor.<arrêt>_temps_de_marche` | temps de marche en minutes | `source`, `margin` |
| `sensor.<arrêt>_prochain_depart_atteignable` | horodatage du premier départ encore attrapable à pied | `line`, `destination`, `platform`, `delay` |
| `sensor.<arrêt>_heure_de_depart_conseillee` | heure à laquelle partir pour ce départ | `line`, `destination`, `departure` |
| `sensor.<arrêt>_partir_dans` | minutes avant de partir, décomptées chaque minute | `line`, `destination`, `leave_at` |
| `binary_sensor.<arrêt>_il_est_temps_de_partir` | `on` à partir de « Avertissement » minutes avant l'heure de départ | `leave_at`, `leave_in`, `line`, `destination` |
| `event.<arrêt>_evenements` | événements de l'arrêt (voir [Événements](https://fiveelements.github.io/ha-idf-mobilite/entites/#evenements)) | `event_type` et données |
| `switch.<arrêt>_interrogation` (configuration) | `off` : l'arrêt n'est plus interrogé | |
| `sensor.<arrêt>_niveau_de_collecte` (diagnostic) | `hot`, `warm`, `cold`, `suspended`, `manual` | `reason`, `interval`, `next_poll`, `freshness` |
| `sensor.<arrêt>_intervalle_de_releve` (diagnostic, désactivé) | intervalle de relevé actuel, en secondes | |

- **Un appareil « API PRIM » par clé** : quota restant par API (`exhausted`
  quand PRIM refuse jusqu'au renouvellement), requêtes PRIM du jour
  (`by_api`, `by_reason`), requêtes économisées (`baseline`,
  `saved_percent`), et la synchronisation : liste « Synchronisation »,
  « Durée de synchronisation », bouton « Activer la synchronisation » et
  « Fin de synchronisation ».

- **Synchronisation situationnelle**, sur l'appareil « API PRIM » : désactivée
  (**aucune requête** PRIM ni open data, redémarrage compris), permanente, ou
  pour une durée (bouton « Activer la synchronisation », 90 min par défaut,
  puis désactivation automatique) ; actions `idf_mobilite.activate` /
  `idf_mobilite.deactivate` et blueprint « Synchro trajet IDF » pour
  synchroniser seulement pendant les trajets.

- **Trajet à pied** : distance et temps de marche depuis la maison (ou une
  autre zone), prochain départ atteignable, heure de départ conseillée,
  « Partir dans » et « Il est temps de partir », calculés dans Home Assistant
  sans aucune requête ni coordonnée publiée.
- **Événements** par arrêt : début et fin de perturbation, départ supprimé ou
  retardé, départ bientôt / il est temps de partir, enregistrés pour ne
  jamais être annoncés deux fois, même après un redémarrage ; **interrupteur
  d'interrogation** par arrêt (économiser le quota la nuit).
- **Actions** `idf_mobilite.get_departures` (depuis le cache, sans requête),
  `idf_mobilite.refresh` (bornée, par arrêt ou pour tout), `idf_mobilite.watch`,
  `idf_mobilite.reset_learning`, `idf_mobilite.activate` et
  `idf_mobilite.deactivate` ; trois **blueprints** (alerte de départ à pied,
  perturbation avant le trajet, synchro trajet).
- **Départs fusionnés** sur plusieurs quais, triés, dédoublonnés, enrichis du nom
  officiel, du mode et des **couleurs de ligne** (référentiel IDFM, cache 24 h).
- **Temps réel ou théorique** distingué (`realtime`), **retard** en minutes,
  **voie**, **code mission** des trains, départs **supprimés**.
- **Info trafic du réseau** en une requête (`disruptions_bulk`) partagée par tous
  les arrêts, filtrée par ligne et par arrêt suivi, classée (interruption,
  perturbation, travaux, équipement…). Repli sur Navitia `line_reports`, ligne
  par ligne et à débit limité, seulement si ce flux manque depuis plus de 30 min.
  Les perturbations qui ne visent qu'un autre arrêt sont écartées, et une panne
  d'équipement n'est jamais comptée comme perturbation.
- **Collecte intelligente** : chaque arrêt est relevé souvent quand il sert
  (planning ou interrupteur de trajet, présence dans une zone, habitudes
  apprises localement, action `idf_mobilite.watch`, demande explicite) et
  rarement sinon, en mode économe, équilibré ou réactif ; un arrêt sans signal
  configuré est relevé comme avant. Compteurs de requêtes du jour et de
  requêtes économisées ; tableaux réaffichés au redémarrage sans requête.
- **Interrogation adaptative** : un quai dont le prochain départ est lointain est
  relevé moins souvent ; minutes et prochain départ sont recalculés chaque
  minute sans requête. L'interrogation automatique peut être coupée et pilotée
  par automatisation (`homeassistant.update_entity`).
- **Quotas PRIM** lus dans les en-têtes, capteurs de quota restant, débit limité
  par API, et réparation « quota bientôt épuisé » (quota du jour épuisé
  compris).
- **Tolérant aux pannes** : un quai en erreur garde ses départs encore à venir
  jusqu'à 30 min après son dernier relevé réussi (l'attribut `errors` dit
  lequel), les messages restent jusqu'au relevé suivant réussi, et un quota
  épuisé (429) ne suspend que l'API concernée.
- **Clé refusée** par `stop-monitoring` → ré-authentification ; **changement de clé** sans perdre les
  arrêts ; **diagnostics** avec clé masquée.
- Les attributs volumineux ne sont **pas enregistrés** par le recorder.
- **Contrat d'attributs versionné** avec les cartes (`contract_version`, schéma
  JSON publié dans la documentation).

## Cartes Lovelace

Les cartes au style de la signalétique IDFM (tableau des départs, état du trafic,
tuile prochain passage) sont dans un dépôt séparé :
**[FiveElements/ha-idf-mobilite-cards](https://github.com/FiveElements/ha-idf-mobilite-cards)**.

## Installation

1. HACS → *Intégrations* → menu ⋮ → *Dépôts personnalisés* →
   `https://github.com/FiveElements/ha-idf-mobilite`, catégorie *Integration*.
2. Installer **Île-de-France Mobilités (PRIM)**, puis redémarrer Home Assistant.
3. *Paramètres → Appareils et services → Ajouter une intégration →
   Île-de-France Mobilités (PRIM)* et saisir la clé API PRIM.
4. Sur la page de l'intégration : **Ajouter un arrêt**.

Prérequis : Home Assistant **2026.12.2** ou plus récent, un compte
[PRIM](https://prim.iledefrance-mobilites.fr) (gratuit) et son jeton.

Documentation complète : **https://fiveelements.github.io/ha-idf-mobilite/**

## Licence

MIT. Données : Île-de-France Mobilités (PRIM), sous les conditions d'utilisation
du portail.
