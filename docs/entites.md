# Entités et données

| Entité | État | Attributs utiles |
| --- | --- | --- |
| `sensor.<arrêt>_prochain_depart` | horodatage du prochain départ non supprimé | `departures`, `messages`, `lines`, `last_update`, `errors` |
| `sensor.<arrêt>_minutes_avant_depart` | minutes entières avant ce départ | `line`, `destination`, `platform`, `delay` |
| `sensor.<arrêt>_messages_trafic` | nombre de messages en cours | `messages` |
| `binary_sensor.<arrêt>_perturbation` | `on` si une perturbation touche une ligne de l'arrêt | `lines`, `titles` |

Les entités sont nommées d'après l'arrêt (`has_entity_name`) ; leurs noms sont
traduits en français et en anglais.

## Rafraîchissement des données

- Les départs de tous les quais sont relevés en parallèle (4 requêtes à la fois
  au plus), à l'intervalle choisi dans les options.
- Le référentiel des lignes (nom, mode, couleurs) est demandé à l'open data IDFM
  pour toute ligne nouvelle, puis rafraîchi une fois par jour.
- Les messages trafic sont relevés à leur propre intervalle, ou immédiatement
  quand une ligne apparaît.

## `departures`

Chaque départ :

| Clé | Exemple | Sens |
| --- | --- | --- |
| `line_id` | `C01742` | identifiant IDFM de la ligne |
| `line_label` | `RER A`, `T3a`, `91` | libellé de signalétique |
| `mode` | `rail`, `metro`, `tram`, `bus` | mode de transport |
| `color`, `text_color` | `#E3051C` | couleurs officielles |
| `destination` | `Gare de Lyon` | destination affichée |
| `expected` | ISO 8601 | heure prévue (temps réel si disponible) |
| `aimed` | ISO 8601 | heure théorique |
| `delay` | `3` | retard en minutes |
| `realtime` | `true` | `false` = horaire théorique seulement |
| `status` | `onTime`, `delayed`, `cancelled`… | statut SIRI |
| `platform` | `2` | voie ou quai |
| `at_stop` | `true` | véhicule à quai |
| `mission` | `ZEUS` | code mission (trains) |

## `messages`

| Clé | Sens |
| --- | --- |
| `severity` | `perturbation`, `information` ou `commercial` |
| `effect` | effet Navitia (`NO_SERVICE`, `SIGNIFICANT_DELAYS`…) quand la source est Navitia |
| `title`, `text` | titre court et texte, sans HTML |
| `lines`, `line_names` | lignes concernées |
| `valid_until` | fin de validité |
| `source` | `siri` ou `navitia` |
