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
depuis l'interface, un arrêt par sous-entrée, et un seul coordinateur interroge
PRIM pour tous les arrêts.

## Fonctionnalités

- **Recherche d'arrêt par nom** dans l'open data IDFM (ou saisie d'un identifiant
  `IDFM:…` / `STIF:…`), choix des quais (directions) et des lignes.
- **Un appareil par arrêt** :

| Entité | État | Attributs utiles |
| --- | --- | --- |
| `sensor.<arrêt>_prochain_depart` | horodatage du prochain départ non supprimé | `departures`, `messages`, `lines`, `last_update`, `errors` |
| `sensor.<arrêt>_minutes_avant_depart` | minutes entières avant ce départ | `line`, `destination`, `platform`, `delay` |
| `sensor.<arrêt>_messages_trafic` | nombre de messages en cours | `messages` |
| `binary_sensor.<arrêt>_perturbation` | `on` si une perturbation touche une ligne de l'arrêt | `lines`, `titles` |

- **Départs fusionnés** sur plusieurs quais, triés, dédoublonnés, enrichis du nom
  officiel, du mode et des **couleurs de ligne** (référentiel IDFM, cache 24 h).
- **Temps réel ou théorique** distingué (`realtime`), **retard** en minutes,
  **voie**, **code mission** des trains, départs **supprimés**.
- **Messages trafic** SIRI `general-message`, avec repli automatique sur l'API
  Navitia `line_reports` quand PRIM répond 404. Seules les perturbations de la
  ligne sont gardées : celles qui ne visent qu'un arrêt (ascenseur d'une gare
  desservie) sont écartées, et une panne d'équipement n'est jamais comptée
  comme perturbation.
- **Tolérant aux pannes** : un quai en erreur garde ses départs encore à venir
  jusqu'à 30 min après son dernier relevé réussi (l'attribut `errors` dit
  lequel), les messages restent jusqu'au relevé suivant réussi, et un quota
  épuisé (429) suspend les relevés 2 min.
- **Clé refusée** par `stop-monitoring` → ré-authentification ; **changement de clé** sans perdre les
  arrêts ; **diagnostics** avec clé masquée.
- Les attributs volumineux ne sont **pas enregistrés** par le recorder.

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
