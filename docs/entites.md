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
  pour toute ligne nouvelle, puis rafraîchi une fois par jour. Une ligne absente
  du référentiel n'est redemandée qu'au rafraîchissement suivant ; si l'open data
  ne répond pas, il est réinterrogé 15 min plus tard.
- Les messages trafic sont relevés à leur propre intervalle, ligne par ligne ;
  une ligne qui apparaît est relevée aussitôt, seule. Sont suivies les lignes du
  filtre, sinon les lignes de l'arrêt et celles vues dans ses départs (utile pour
  un arrêt saisi par identifiant).
- Un quai qui ne répond pas garde ses départs encore à venir pendant 30 min
  après son dernier relevé réussi ; `errors` le nomme et `last_update` donne
  l'heure du plus ancien relevé affiché.
- Une réponse 429 (quota épuisé) suspend tous les relevés pendant 2 min.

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
| `delay` | `3` | retard en minutes (départ prévu contre départ théorique, sinon arrivée contre arrivée) |
| `realtime` | `true` | `false` = horaire théorique seulement |
| `status` | `onTime`, `delayed`, `early`, `cancelled`… | statut SIRI, ou déduit du retard quand PRIM n'en donne pas |
| `platform` | `2` | voie ou quai de départ |
| `at_stop` | `true` | véhicule à quai |
| `mission` | `ZEUS` | code mission (trains) |

## `messages`

| Clé | Sens |
| --- | --- |
| `severity` | `perturbation`, `information` ou `commercial` ; une panne d'ascenseur ou d'escalier mécanique est toujours `information` |
| `effect` | effet Navitia (`NO_SERVICE`, `SIGNIFICANT_DELAYS`…) quand la source est Navitia |
| `title`, `text` | titre court et texte, sans HTML |
| `lines`, `line_names` | lignes concernées |
| `valid_until` | fin de validité ; `null` = jusqu'à nouvel ordre |
| `source` | `siri` ou `navitia` |
