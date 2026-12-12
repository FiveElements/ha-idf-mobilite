# Entités et données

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

Les entités sont nommées d'après l'arrêt (`has_entity_name`) ; leurs noms sont
traduits en français et en anglais. « Prochain départ », « Minutes avant
départ », « Retard » et « Statut » sont recalculés chaque minute à partir du
dernier relevé, sans requête : un départ passé disparaît dès la minute suivante.

## Appareil « API PRIM »

Un appareil de service par entrée porte les capteurs de **quota restant** du
jour, en requêtes (catégorie diagnostic) :

| Entité | Activée par défaut | Attributs |
| --- | --- | --- |
| Quota restant : départs | oui | `limit_day`, `limit_second`, `remaining_second`, `blocked_until`, `used_today`… |
| Quota restant : Navitia | non | idem |
| Quota restant : info trafic réseau | non | idem |

Ils se mettent à jour au plus une fois par minute, d'après les en-têtes
`x-ratelimit-*` des réponses PRIM.

## Rafraîchissement des données

- Les départs de tous les quais sont relevés en parallèle (4 requêtes à la fois
  au plus). Avec l'**interrogation adaptative** (option, activée par défaut), un
  quai dont le prochain départ est à moins de 20 min est relevé à l'intervalle
  choisi ; au-delà, toutes les 5 min au plus, et toutes les 15 min au-delà
  d'une heure ou sans départ. Quand le quota journalier ne tiendrait pas
  jusqu'à son renouvellement, les intervalles sont allongés d'autant.
- Le référentiel des lignes (nom, mode, couleurs) est demandé à l'open data IDFM
  pour toute ligne nouvelle, puis rafraîchi une fois par jour. Une ligne absente
  du référentiel n'est redemandée qu'au rafraîchissement suivant ; si l'open data
  ne répond pas, il est réinterrogé 15 min plus tard.
- L'info trafic vient d'un **flux unique pour tout le réseau**
  (`disruptions_bulk`), téléchargé une fois par intervalle de messages pour toute
  l'instance, quels que soient le nombre d'arrêts, de lignes ou de clés. Chaque
  arrêt n'en garde que les perturbations de ses lignes et de ses arrêts. Sont
  suivies les lignes du filtre, sinon les lignes de l'arrêt et celles vues dans
  ses départs (utile pour un arrêt saisi par identifiant).
- Si ce flux manque depuis plus de 30 min, l'intégration se replie sur Navitia
  `line_reports`, ligne par ligne et à débit limité ; elle y renonce dès que le
  flux revient.
- Un quai qui ne répond pas garde ses départs encore à venir pendant 30 min
  après son dernier relevé réussi ; `errors` le nomme et `last_update` donne
  l'heure du plus ancien relevé affiché.
- Une réponse 429 ne suspend que l'API concernée : le délai `Retry-After` est
  respecté ; un quota journalier épuisé est réessayé après 15 min, puis 30 min,
  1 h et 2 h.
- Interrogation désactivée (options système de l'entrée) : plus aucun relevé
  automatique ; `homeassistant.update_entity` sur une entité de l'arrêt relève
  tous ses quais, et sur « Messages trafic » ou « Perturbation », l'info trafic.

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
| `running` | `true` | `false` pour un départ supprimé ou sans montée |
| `journey_ref` | | identifiant SIRI de la course |
| `direction_ref` | | identifiant SIRI de la direction |
| `destination_name` | `Gare de Lyon` | destination annoncée par SIRI |
| `quay_ref` | `STIF:StopPoint:Q:…:` | quai de départ |
| `boarding` | `true` | `false` quand la montée est impossible (train sans arrêt) |
| `vehicle_features` | `["shortTrain"]` | caractéristiques du véhicule |
| `train_length` | `short`, `long`, `null` | longueur du train quand PRIM la donne |
| `siri_status` | `onTime` | statut SIRI brut (`status` passe à `delayed` dès 2 min de retard) |

## `messages`

| Clé | Sens |
| --- | --- |
| `severity` | `perturbation`, `information` ou `commercial` ; une panne d'ascenseur ou d'escalier mécanique est toujours `information` |
| `effect` | effet Navitia (`NO_SERVICE`, `SIGNIFICANT_DELAYS`…) quand la source est Navitia |
| `title`, `text` | titre court et texte, sans HTML |
| `lines`, `line_names` | lignes concernées |
| `valid_until` | fin de validité ; `null` = jusqu'à nouvel ordre |
| `source` | `bulk` (flux réseau), `navitia` (repli) ou `siri` |
| `category` | `interrupted`, `partially_interrupted`, `stop_closed`, `disrupted`, `information` ou `equipment` |
| `cause` | `PERTURBATION`, `TRAVAUX`… quand la source le donne |
| `scope` | `network`, `line` ou `stop` |
| `active_from`, `updated_at` | début de la période en cours, dernière mise à jour |
| `sections` | tronçons touchés (`from`, `to`) |

Les messages sont triés : perturbations d'abord, puis par gravité de catégorie,
puis du plus récent au plus ancien.

## `lines`

Chaque ligne de l'arrêt : `line_id`, `line_name`, `line_label`, `mode`,
`network`, `operator`, `color`, `text_color`, et `traffic_status` (`ok`, `info`, `warn`, `stop`) déduit de ses messages.

## Contrat des cartes

Les cartes lisent les attributs de « Prochain départ ». Leur forme est un contrat
versionné : `contract_version` vaut `1`, et une version ne fait qu'**ajouter**
des clés. Le schéma JSON est publié :
[next_departure.v1.json](contract/next_departure.v1.json).

Autres attributs de « Prochain départ » : `traffic_status` (le pire état des
lignes de l'arrêt), `polling` (`false` quand l'interrogation automatique est
désactivée) et `next_poll` (heure du prochain relevé prévu).
