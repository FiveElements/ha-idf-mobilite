# Entités et données

| Entité | État | Attributs utiles |
| --- | --- | --- |
| `sensor.<arrêt>_prochain_depart` | horodatage du prochain départ non supprimé | `departures`, `messages`, `lines`, `traffic_status`, `last_update`, `errors` |
| `sensor.<arrêt>_minutes_avant_depart` | minutes entières avant ce départ | `line`, `destination`, `platform`, `delay` |
| `sensor.<arrêt>_messages_trafic` | nombre de messages en cours | `messages` |
| `sensor.<arrêt>_retard_du_prochain_depart` | retard en minutes du prochain départ | |
| `sensor.<arrêt>_statut_du_prochain_depart` | `on_time`, `delayed`, `early`, `at_stop`, `theoretical` | `cancelled_count` |
| `sensor.<arrêt>_etat_du_trafic` | `ok`, `info`, `warn`, `stop` (inconnu tant que l'arrêt n'a jamais été relevé) | `lines` |
| `binary_sensor.<arrêt>_perturbation` | `on` si une perturbation touche une ligne de l'arrêt | `lines`, `titles`, `categories` |
| `sensor.<arrêt>_dernier_releve` (diagnostic) | heure du plus ancien relevé affiché | `errors` |
| `sensor.<arrêt>_distance_a_pied` | distance à pied jusqu'au quai le plus proche (m, arrondie à 10 m) | `source` |
| `sensor.<arrêt>_temps_de_marche` | temps de marche en minutes | `source`, `margin` |
| `sensor.<arrêt>_prochain_depart_atteignable` | horodatage du premier départ encore attrapable à pied | `line`, `destination`, `platform`, `delay` |
| `sensor.<arrêt>_heure_de_depart_conseillee` | heure à laquelle partir pour ce départ | `line`, `destination`, `departure` |
| `sensor.<arrêt>_partir_dans` | minutes avant de partir, décomptées chaque minute | `line`, `destination`, `leave_at` |
| `binary_sensor.<arrêt>_il_est_temps_de_partir` | `on` à partir de « Avertissement » minutes avant l'heure de départ | `leave_at`, `leave_in`, `line`, `destination` |
| `event.<arrêt>_evenements` | événements de l'arrêt (voir [Événements](#evenements)) | `event_type` et données |
| `switch.<arrêt>_interrogation` (configuration) | `off` : l'arrêt n'est plus interrogé | |
| `sensor.<arrêt>_niveau_de_collecte` (diagnostic) | `hot`, `warm`, `cold`, `suspended`, `manual` | `reason`, `interval`, `next_poll`, `freshness` |
| `sensor.<arrêt>_intervalle_de_releve` (diagnostic, désactivé) | intervalle de relevé actuel, en secondes | |

Les entités sont nommées d'après l'arrêt (`has_entity_name`) ; leurs noms sont
traduits en français et en anglais. « Prochain départ », « Minutes avant
départ », « Retard », « Statut » et les entités de marche sont recalculés chaque
minute à partir du dernier relevé, sans requête : un départ passé disparaît dès
la minute suivante, « Partir dans » décompte même avec un relevé toutes les
15 min.

## Trajet à pied

Les six entités de marche existent quand le **trajet à pied** de l'arrêt est
activé (c'est le cas par défaut, y compris pour les arrêts ajoutés avant cette
version ; voir [Configuration](configuration.md#trajet-a-pied)).

- **Distance à pied** : distance à vol d'oiseau entre la zone de départ et le
  quai le plus proche, multipliée par le facteur de détour, arrondie à 10 m.
- **Temps de marche** : distance ÷ vitesse, arrondi à la minute supérieure ;
  avec la méthode « Fixe », le temps saisi.
- **Heure de départ conseillée** de chaque passage : heure du passage − marche
  depuis son quai − marge, **arrondie à la minute inférieure** (partir un peu
  tôt plutôt que trop tard). Elle est publiée dans `departures[].leave_at`.
- **Prochain départ atteignable** : premier passage qui roule, des « Lignes pour
  les alertes » (toutes par défaut), dont l'heure de départ conseillée n'est pas
  encore passée.
- **Partir dans** : minutes jusqu'à cette heure, arrondies au-dessus (0 =
  maintenant).
- **Il est temps de partir** : `on` quand « Partir dans » ≤ « Avertissement ».
  Sur une ligne très fréquente (métro), il peut rester `on` longtemps : c'est
  attendu, l'événement `time_to_leave` est le bon déclencheur ponctuel.

Exemple : maison à 445 m à vol d'oiseau du quai, détour 1,3 → 578 m (affiché
580 m) ; à 4,5 km/h → 7 min 43 s (affiché 8 min) ; marge 2 min ; passage à
08:20 → partir à **08:10**.

Aucune coordonnée n'est publiée, journalisée ni incluse dans les diagnostics :
seules la distance arrondie et les minutes le sont.

## Événements

L'entité `event.<arrêt>_evenements` émet :

| `event_type` | Quand | Données |
| --- | --- | --- |
| `disruption_started` | une perturbation apparaît sur une ligne de l'arrêt | `message_id`, `lines`, `line_names`, `title`, `effect`, `category`, `valid_until` |
| `disruption_ended` | elle disparaît (pas pendant une panne de l'info trafic) | `message_id`, `lines`, `line_names`, `title` |
| `departure_cancelled` | un départ de l'heure à venir est supprimé, une fois par passage | `journey_ref`, `line_id`, `line`, `line_name`, `destination`, `platform`, `aimed`, `expected` |
| `departure_delayed` | un départ de l'heure à venir atteint le seuil de retard, puis chaque palier suivant | idem + `delay`, `previous_delay` |
| `leave_soon` | l'heure de départ conseillée d'un passage est à « Avertissement » minutes ou moins, une fois par passage | idem + `departure`, `departure_time` (HH:MM locale), `leave_at`, `leave_in`, `walk_time` |
| `time_to_leave` | l'heure de départ conseillée d'un passage est atteinte, une fois par passage | idem + `late`, `warned` |

`leave_soon` et `time_to_leave` sont émis pour **chaque passage à venir** qui a
une heure de départ conseillée (`departures[].leave_at`), pas seulement pour le
prochain atteignable : une alerte filtrée sur une ligne ou une destination se
déclenche même si un autre passage part avant. Les passages supprimés ou sans
montée sont exclus, et seules comptent les « Lignes pour les alertes » de
l'arrêt quand elles sont choisies. Les entités « Prochain départ atteignable »,
« Heure de départ conseillée », « Partir dans » et « Il est temps de partir »
gardent leur sens : le prochain passage atteignable.

Un passage est reconnu d'un relevé à l'autre par sa course et son heure
théorique (un bus en boucle qui repasse par l'arrêt est donc annoncé à chaque
passage). Sans identifiant de course ni heure théorique, il est rapproché du
passage de même ligne, même destination et même quai annoncé à 3 min près ;
un passage qui ne se rapproche d'aucun autre n'émet rien à sa première
apparition, pour ne jamais annoncer deux fois le même.

Au premier relevé d'un arrêt, l'état courant sert de référence : rien n'est
émis, sauf `time_to_leave` (`warned` à `false`) pour un passage dont l'heure
de départ conseillée est atteinte à ce moment-là (synchronisation activée
pendant la minute où il faut partir). Ce que chaque arrêt a déjà annoncé
(perturbations, départs supprimés ou retardés, `leave_soon` et
`time_to_leave` de chaque passage) est enregistré
(`.storage/idf_mobilite.<entrée>.events`, 7 jours au plus) et relu au
redémarrage et au rechargement : une perturbation déjà annoncée ne l'est pas
deux fois, une perturbation commencée pendant l'arrêt de Home Assistant ou
pendant la désactivation est annoncée au premier relevé, et le
`time_to_leave` d'un passage averti avant le redémarrage garde `warned` à
`true`.

Un arrêt dont l'interrogation est coupée n'émet rien. Une clé dont la
[synchronisation](configuration.md#synchronisation-situationnelle) est
désactivée n'émet plus rien non plus, à une exception près : un passage qui a
déjà reçu `leave_soon` reçoit encore son `time_to_leave` à l'heure dite,
calculé depuis le dernier relevé, sans requête, tant que ce relevé a moins de
5 min. À la reprise de la synchronisation, les événements attendent des
départs et une info trafic relevés depuis la reprise : une perturbation
commencée entre-temps est annoncée, un départ passé entre-temps ne l'est pas.
Les départs relevés il y a plus de 5 min n'émettent rien.

`time_to_leave` porte deux indicateurs. `late` (`true`) : l'heure conseillée
est passée entre deux relevés alors que `leave_soon` avait été émis ; le
départ lui-même est encore à venir, `time_to_leave` est émis en rattrapage
avec `leave_in` à 0. `warned` : `leave_soon` a déjà été émis pour ce passage ;
`false` quand le passage est apparu directement à son heure de départ, ce qui
permet à une alerte réglée en avance de ne pas le manquer. Le seuil de retard se règle dans les [options](configuration.md#options).

Chaque événement est aussi émis sur le bus sous le type `idf_mobilite_event`,
avec `device_id`, `entity_id` et `event_type` : c'est ce qu'utilisent les
[blueprints](blueprints.md), qui désignent l'arrêt par son appareil.

## Appareil « API PRIM »

Un appareil de service par entrée porte les capteurs de **quota restant** du
jour, en requêtes (catégorie diagnostic) :

| Entité | Activée par défaut | Attributs |
| --- | --- | --- |
| Quota restant : départs | oui | `limit_day`, `limit_second`, `remaining_second`, `blocked_until`, `exhausted`, `used_today`… |
| Quota restant : Navitia | non | idem |
| Quota restant : info trafic réseau | non | idem |
| Requêtes PRIM aujourd'hui | oui | `by_api`, `by_reason` |
| Requêtes économisées aujourd'hui | oui | `baseline`, `saved_percent` |

Il porte aussi les entités de la
[synchronisation situationnelle](configuration.md#synchronisation-situationnelle) :

| Entité | État |
| --- | --- |
| `select.api_prim_synchronisation` | `off` (Désactivée), `on` (Permanente), `timed` (Pour une durée) |
| `number.api_prim_duree_de_synchronisation` (configuration) | durée du bouton, en minutes (5 à 720, 90 par défaut) |
| `button.api_prim_activer_la_synchronisation` | synchronise pour cette durée |
| `sensor.api_prim_fin_de_synchronisation` | horodatage de fin d'une synchronisation pour une durée, inconnu sinon |

`exhausted` vaut `true` quand PRIM refuse l'API jusqu'au renouvellement du
quota du jour (la réparation « Quota PRIM bientôt épuisé » le signale aussi).

Avec plusieurs clés (plusieurs entrées), chaque appareil s'appelle « API PRIM
(<titre de l'entrée>) » et les entités créées ensuite en prennent le nom ;
avec une seule clé, il reste « API PRIM » et les identifiants d'entité
ci-dessus ne changent pas. Les appareils d'arrêt ont l'identifiant de modèle
`stop`, l'appareil « API PRIM » `api` : les sélecteurs d'appareil des actions
et des blueprints ne proposent que les arrêts.

Ils se mettent à jour au plus une fois par minute, d'après les en-têtes
`x-ratelimit-*` des réponses PRIM. Les deux compteurs de requêtes repartent de
zéro à minuit (heure locale), même sans relevé ; « économisées » compare les relevés
`stop-monitoring` à ce qu'aurait coûté un relevé fixe de tous les quais à
l'intervalle Départs (`baseline`).

## Rafraîchissement des données

- Chaque arrêt a un [niveau de collecte](configuration.md#collecte-intelligente)
  (chaud, tiède, froid, suspendu) qui fixe l'intervalle de ses quais ; 4 quais
  au plus sont relevés par réveil, les autres sont étalés.
- Les départs de tous les quais sont relevés en parallèle (4 requêtes à la fois
  au plus). Avec l'**interrogation adaptative** (option, activée par défaut), un
  quai dont le prochain départ est à moins de 20 min est relevé à l'intervalle
  choisi ; au-delà, toutes les 5 min au plus, et toutes les 15 min au-delà
  d'une heure ou sans départ. Quand le quota journalier ne tiendrait pas
  jusqu'à son renouvellement, les intervalles sont allongés d'autant.
- Le référentiel des lignes (nom, mode, couleurs) est demandé à l'open data IDFM
  pour toute ligne nouvelle, puis rafraîchi une fois par jour. Une ligne absente
  du référentiel n'est redemandée qu'au rafraîchissement suivant ; si l'open data
  ne répond pas, il est réinterrogé 15 min plus tard. Ce référentiel, et la
  position des quais trouvée dans l'open data pour un arrêt qui n'en avait pas,
  sont enregistrés (`.storage/idf_mobilite.<entrée>.reference`) et relus avant
  le premier relevé : après un redémarrage ou un rechargement, les lignes
  gardent leur nom et leur couleur et le trajet à pied reste calculé, même
  synchronisation désactivée.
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
- `homeassistant.update_entity` sur une entité de l'arrêt relève ses quais (pas
  ceux des autres arrêts), sauf un quai relevé il y a moins de 20 s (60 s
  quand le quota du jour est fortement dégradé) ; sur
  « Messages trafic » ou « Perturbation », il relit l'info trafic.
- Interrogation désactivée (options système de l'entrée) : plus aucun relevé
  automatique ; `homeassistant.update_entity` sur une entité d'un arrêt relève
  alors tous les quais de l'entrée, comme avant la collecte intelligente.
- Au redémarrage, les tableaux de moins de 30 min sont réaffichés sans requête
  (fraîcheur `restored`).
- [Synchronisation](configuration.md#synchronisation-situationnelle)
  désactivée : aucune requête PRIM ni open data, redémarrage et rechargement
  compris ; les départs connus restent affichés jusqu'à ce qu'ils soient
  passés.
- Info trafic : quand le flux réseau n'a pas été relu depuis plus de 30 min
  alors que la synchronisation est active, `errors` contient
  `disruptions_bulk: stale`.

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
| `leave_at` | ISO 8601 | heure de départ conseillée à pied pour ce passage, `null` sans trajet à pied |
| `observed_at` | ISO 8601 | heure du relevé qui a donné ce passage |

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
| `cause` | `perturbation`, `travaux` ou `information`, en minuscules, quand la source le donne |
| `scope` | `network`, `line` ou `stop` |
| `active_from`, `updated_at` | début de la période en cours, dernière mise à jour |
| `sections` | tronçons touchés (`from`, `to`) |

Les messages sont triés : perturbations d'abord, puis par gravité de catégorie,
puis du plus récent au plus ancien.

## `lines`

Chaque ligne de l'arrêt : `line_id`, `line_name`, `line_label`, `mode`,
`network`, `operator`, `color`, `text_color`, et `traffic_status` (`ok`, `info`, `warn`, `stop`) déduit de ses messages ;
`null` tant que l'arrêt n'a jamais été relevé (rien ne dit alors que le trafic
est normal).

## Contrat des cartes

Les cartes lisent les attributs de « Prochain départ ». Leur forme est un contrat
versionné : `contract_version` vaut `1`, et une version ne fait qu'**ajouter**
des clés. Le schéma JSON est publié :
[next_departure.v1.json](contract/next_departure.v1.json).

Autres attributs de « Prochain départ » : `traffic_status` (le pire état des
lignes de l'arrêt, `null` tant que l'arrêt n'a jamais été relevé ; le capteur
« État du trafic » est alors inconnu), `polling` (`false` quand
l'interrogation automatique est désactivée, que l'interrupteur
« Interrogation » de l'arrêt est coupé ou que l'arrêt est suspendu :
synchronisation désactivée, mode économe sans personne, quota),
`system_polling` (toujours présent : `false` seulement quand l'interrogation
est désactivée dans les options système de l'entrée, ce qui distingue ce cas
d'un arrêt simplement suspendu), `next_poll` (heure du prochain relevé prévu), `walk`
(`null` sans trajet à pied) et, pour la
[collecte intelligente](configuration.md#collecte-intelligente) :
`interest` (`hot`, `warm`, `cold`, `suspended`, `manual`),
`interest_reason` (dont `sync` pour une synchronisation pour une durée et
`sync_off` pour une synchronisation désactivée), `poll_interval` (secondes, `null` sans relevé
périodique), `freshness` (`fresh`, `recent`, `stale`, `restored`, `none`)
et `data_age` (secondes depuis le plus ancien relevé affiché). Pour la
[synchronisation](configuration.md#synchronisation-situationnelle), toujours
présents : `sync_mode` (`off`, `on` ou `timed`) et `sync_until` (ISO 8601
avec fuseau pour `timed`, `null` sinon). Les cartes
peuvent s'en servir pour signaler des données anciennes ; elles n'ont rien à
appeler pour autant. `walk` :

```json
{"minutes": 8, "distance_m": 580, "margin": 2, "warn_before": 5, "source": "estimate"}
```

`walk`, `poll_interval`, `freshness` et `data_age` ne sont pas enregistrés par
le recorder, comme le tableau des départs.
