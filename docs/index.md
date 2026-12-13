# Île-de-France Mobilités (PRIM)

Prochains passages en temps réel, messages trafic et perturbations des
transports d'Île-de-France (bus, tram, métro, RER, Transilien) dans Home
Assistant, à partir de l'API [PRIM](https://prim.iledefrance-mobilites.fr)
d'Île-de-France Mobilités.

L'intégration se configure entièrement depuis l'interface : une clé API, puis un
**arrêt** par sous-entrée. Chaque arrêt devient un appareil avec ses entités ;
un appareil « API PRIM » porte les capteurs de quota et la
[synchronisation](configuration.md#synchronisation-situationnelle) : désactivée
(aucune requête), permanente ou pour une durée.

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
| `event.<arrêt>_evenements` | événements de l'arrêt (voir [Événements](entites.md#evenements)) | `event_type` et données |
| `switch.<arrêt>_interrogation` (configuration) | `off` : l'arrêt n'est plus interrogé | |
| `sensor.<arrêt>_niveau_de_collecte` (diagnostic) | `hot`, `warm`, `cold`, `suspended`, `manual` | `reason`, `interval`, `next_poll`, `freshness` |
| `sensor.<arrêt>_intervalle_de_releve` (diagnostic, désactivé) | intervalle de relevé actuel, en secondes | |

L'appareil « API PRIM » porte les capteurs de quota restant par API (attribut
`exhausted`), « Requêtes PRIM aujourd'hui », « Requêtes économisées
aujourd'hui » et les entités de synchronisation (liste, durée, bouton, fin) ;
voir [Entités](entites.md#appareil-api-prim).

Les cartes Lovelace au style IDFM sont publiées à part :
[ha-idf-mobilite-cards](https://fiveelements.github.io/ha-idf-mobilite-cards/).

## Cas d'usage

- un tableau des prochains départs dans l'entrée, sur une tablette ;
- une notification « tram dans 5 min » le matin en semaine ;
- une alerte quand une ligne habituelle est perturbée ou interrompue ;
- un voyant (lumière, LED) qui change de couleur selon le temps restant ;
- « il est temps de partir » d'après le temps de marche depuis la maison, avec
  le [blueprint d'alerte de départ](blueprints.md) ;
- couper l'interrogation d'un arrêt la nuit pour économiser le quota ;
- ne synchroniser qu'au moment de partir, le reste du temps sans aucune
  requête (voir l'[exemple du matin](exemples.md#synchroniser-le-matin-en-semaine)).
