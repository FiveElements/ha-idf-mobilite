# Île-de-France Mobilités (PRIM)

Prochains passages en temps réel, messages trafic et perturbations des
transports d'Île-de-France (bus, tram, métro, RER, Transilien) dans Home
Assistant, à partir de l'API [PRIM](https://prim.iledefrance-mobilites.fr)
d'Île-de-France Mobilités.

L'intégration se configure entièrement depuis l'interface : une clé API, puis un
**arrêt** par sous-entrée. Chaque arrêt devient un appareil avec ses entités ;
un appareil « API PRIM » porte les capteurs de quota.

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

Les cartes Lovelace au style IDFM sont publiées à part :
[ha-idf-mobilite-cards](https://fiveelements.github.io/ha-idf-mobilite-cards/).

## Cas d'usage

- un tableau des prochains départs dans l'entrée, sur une tablette ;
- une notification « tram dans 5 min » le matin en semaine ;
- une alerte quand une ligne habituelle est perturbée ou interrompue ;
- un voyant (lumière, LED) qui change de couleur selon le temps restant.
