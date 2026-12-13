# Actions

L'intégration enregistre six actions, utilisables dans les automatisations,
les scripts et *Outils de développement → Actions*.

## `idf_mobilite.get_departures`

Renvoie les prochains départs d'un ou plusieurs arrêts **depuis le dernier
relevé** : aucune requête PRIM, aucun coût de quota. L'action ne renvoie qu'une
réponse (`response_variable`).

| Champ | Requis | Défaut | Rôle |
| --- | --- | --- | --- |
| `device_id` | oui | | Appareil(s) d'arrêt de l'intégration. |
| `lines` | non | toutes | Lignes à garder : indice (`T9`, `RER Z`, `Z`) ou identifiant IDFM (`C09001`), casse indifférente. |
| `destination` | non | toutes | Partie du nom de la destination, casse indifférente. |
| `limit` | non | 10 | Départs renvoyés par arrêt (1 à 50). |
| `include_not_running` | non | `false` | Renvoie aussi les départs supprimés, partis ou sans montée. |

Réponse :

```json
{
  "stops": [
    {
      "device_id": "0123456789abcdef0123456789abcdef",
      "stop_name": "Gare Démo",
      "contract_version": 1,
      "last_update": "2026-12-12T07:58:00+00:00",
      "polling": true,
      "system_polling": true,
      "sync_mode": "timed",
      "sync_until": "2026-12-12T09:00:00+00:00",
      "traffic_status": "ok",
      "walk": {"minutes": 8, "distance_m": 580, "margin": 2, "warn_before": 5, "source": "estimate"},
      "departures": [
        {"line_id": "C09001", "line_label": "T9", "destination": "Terminus Nord",
         "expected": "2026-12-12T08:04:00+00:00", "minutes": 4, "delay": 0,
         "running": true, "leave_at": "2026-12-12T07:54:00+00:00", "…": "…"}
      ]
    }
  ]
}
```

Les départs ont les clés de l'attribut [`departures`](entites.md#departures),
plus `minutes` (minutes entières avant le départ, au moment de l'appel).
`sync_mode` et `sync_until` donnent l'état de la
[synchronisation](configuration.md#synchronisation-situationnelle) de la clé,
`system_polling` vaut `false` quand l'interrogation est désactivée dans les
options système de l'entrée, et `traffic_status` vaut `null` tant que
l'arrêt n'a jamais été relevé.

Erreurs : un appareil qui n'est pas un arrêt de l'intégration (l'appareil « API
PRIM » compris) ou une entrée non chargée lèvent une erreur de validation
traduite. Le sélecteur d'appareil de l'interface ne propose d'ailleurs que les
arrêts (identifiant de modèle `stop`), pour cette action comme pour
`refresh`, `watch` et `reset_learning`.

Exemple :

```yaml
actions:
  - action: idf_mobilite.get_departures
    data:
      device_id: 0123456789abcdef0123456789abcdef
      lines: [T9]
      limit: 3
    response_variable: reponse
  - action: persistent_notification.create
    data:
      message: >
        {% for d in reponse.stops[0].departures %}
        {{ d.line_label }} {{ d.destination }} dans {{ d.minutes }} min
        {% endfor %}
```

## `idf_mobilite.refresh`

Relève tout de suite les départs de tous les quais des arrêts actifs (un appel
`stop-monitoring` par quai), ou ceux des arrêts donnés par `device_id`.

| Champ | Requis | Défaut | Rôle |
| --- | --- | --- | --- |
| `config_entry_id` | non | toutes les entrées chargées | Entrée (clé API) à actualiser. |
| `device_id` | non | | Arrêt(s) à relever, eux seuls ; ils deviennent chauds quelques minutes (voir [Collecte intelligente](configuration.md#collecte-intelligente)). Exclusif avec `config_entry_id`. |
| `include_messages` | non | `false` | Relit aussi l'info trafic ; le flux réseau partagé n'est retéléchargé que s'il est dû. |

Garde-fous de quota, sous forme d'erreurs traduites :

- **moins de 20 s** après le dernier relevé : refusé (`refresh_too_soon`) ;
  une automatisation en boucle ne peut pas dépasser trois relevés par minute.
  Avec `device_id`, un quai relevé il y a moins de 20 s est simplement sauté ;
- tous les arrêts visés ont leur interrupteur d'interrogation coupé : refusé
  (`stop_polling_off`), sans aucune requête ;
- pendant une **pause demandée par PRIM** (réponse 429 sur les départs) :
  refusé (`rate_limited`), avec l'heure de reprise ;
- [synchronisation](configuration.md#synchronisation-situationnelle)
  **désactivée** : refusé (`sync_disabled`), sans aucune requête.

Un relevé qui échoue (clé refusée, quota, PRIM en panne sur un quai) lève
l'erreur `refresh_failed` avec la cause : une automatisation le voit, au lieu
d'un succès silencieux. Sans aucune entrée chargée, l'action échoue
(`entry_not_loaded`).

Un arrêt dont l'[interrupteur d'interrogation](configuration.md#couper-linterrogation-dun-arret)
est coupé n'est pas relevé ; si aucun arrêt visé ne reste, l'action échoue
(`stop_polling_off`) au lieu de réussir sans rien faire.

## `idf_mobilite.watch`

Garde des arrêts **chauds** pendant un moment : avant de partir, pendant un
trajet, quand un écran mural s'allume. Un arrêt dont le dernier relevé est plus
ancien que l'intervalle chaud est relevé tout de suite (dans la limite de 20 s
entre deux relevés d'un quai, 60 s quand le quota est fortement dégradé, et du
quota).

| Champ | Requis | Défaut | Rôle |
| --- | --- | --- | --- |
| `device_id` | oui | | Appareil(s) d'arrêt de l'intégration. |
| `minutes` | non | 30 | Durée, de 1 à 240 min ; `0` annule une surveillance en cours. |

Une nouvelle surveillance ne raccourcit pas une surveillance plus longue déjà
en cours. Un arrêt dont l'interrupteur d'interrogation est coupé est écarté :
il ne réveille pas la clé, et si tous les arrêts visés sont coupés, l'action
échoue (`stop_polling_off`) sans rien changer. Si la
[synchronisation](configuration.md#synchronisation-situationnelle) de la clé
est désactivée, surveiller l'arrêt la synchronise « Pour une durée » jusqu'à
la fin de la surveillance, puis elle se désactive de nouveau : pendant ce
temps, **tous les arrêts de la clé** sont chauds, pas seulement ceux
surveillés. Une synchronisation pour une durée qui finirait plus tôt est
prolongée jusqu'à la fin de la surveillance (jamais raccourcie) ; une
synchronisation permanente le reste. Avec l'interrogation désactivée
dans les options système, la surveillance se limite à un relevé immédiat. Elle compte aussi pour l'[apprentissage des habitudes](configuration.md#habitudes).

```yaml
actions:
  - action: idf_mobilite.watch
    data:
      device_id: 0123456789abcdef0123456789abcdef
      minutes: 20
```

## `idf_mobilite.activate`

Active la [synchronisation](configuration.md#synchronisation-situationnelle)
d'une clé : pour de bon, pour une durée ou jusqu'à une heure.

| Champ | Requis | Défaut | Rôle |
| --- | --- | --- | --- |
| `config_entry_id` | non | toutes les entrées chargées | Entrée (clé API) à synchroniser. |
| `device_id` | non | | Arrêt(s) (leur clé est synchronisée et ils sont [surveillés](#idf_mobilitewatch) jusqu'à la fin ; sans `duration` ni `until`, surveillés 30 min) ou appareil « API PRIM ». Exclusif avec `config_entry_id`. |
| `duration` | non | | Durée en minutes, de 1 à 1 440. Exclusif avec `until`. |
| `until` | non | | Heure de fin : `09:00` (aujourd'hui, dans le fuseau de Home Assistant) ou date et heure ISO 8601, dans les 24 h. |
| `extend` | non | `true` | Ne raccourcit pas une synchronisation qui finit plus tard et ne rétrograde pas une synchronisation permanente. `false` : l'heure de fin donnée s'applique telle quelle. |

Sans `duration` ni `until`, la synchronisation devient **permanente**. Une
heure de fin passée (`sync_until_past`), à plus de 24 h
(`sync_until_too_far`) ou illisible (`sync_until_invalid`) est refusée.

```yaml
actions:
  - action: idf_mobilite.activate
    data:
      config_entry_id: 0123456789abcdef0123456789abcdef
      until: "09:00"
```

## `idf_mobilite.deactivate`

Désactive la synchronisation : plus aucune requête PRIM ni open data pour la
clé, jusqu'à la prochaine activation.

| Champ | Requis | Défaut | Rôle |
| --- | --- | --- | --- |
| `config_entry_id` | non | toutes les entrées chargées | Entrée (clé API) à désactiver. |
| `device_id` | non | | Arrêt(s) ou appareil « API PRIM » dont la clé est désactivée. Exclusif avec `config_entry_id`. |

## `idf_mobilite.reset_learning`

Efface les [habitudes apprises](configuration.md#habitudes) des arrêts donnés,
ou de tous les arrêts sans `device_id`. Aucune requête. Réservée aux
administrateurs.

| Champ | Requis | Défaut | Rôle |
| --- | --- | --- | --- |
| `device_id` | non | tous les arrêts | Appareil(s) d'arrêt dont oublier les habitudes. |
