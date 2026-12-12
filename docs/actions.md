# Actions

L'intégration enregistre quatre actions, utilisables dans les automatisations,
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

Erreurs : un appareil qui n'est pas un arrêt de l'intégration (l'appareil « API
PRIM » compris) ou une entrée non chargée lèvent une erreur de validation
traduite.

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
| `device_id` | non | | Arrêt(s) à relever, eux seuls ; ils deviennent chauds quelques minutes (voir [Collecte intelligente](configuration.md#collecte-intelligente)). |
| `include_messages` | non | `false` | Relit aussi l'info trafic ; le flux réseau partagé n'est retéléchargé que s'il est dû. |

Garde-fous de quota, sous forme d'erreurs traduites :

- **moins de 20 s** après le dernier relevé : refusé (`refresh_too_soon`) ;
  une automatisation en boucle ne peut pas dépasser trois relevés par minute.
  Avec `device_id`, un quai relevé il y a moins de 20 s est simplement sauté ;
- pendant une **pause demandée par PRIM** (réponse 429 sur les départs) :
  refusé (`rate_limited`), avec l'heure de reprise.

Un arrêt dont l'[interrupteur d'interrogation](configuration.md#couper-linterrogation-dun-arret)
est coupé n'est pas relevé.

## `idf_mobilite.watch`

Garde des arrêts **chauds** pendant un moment : avant de partir, pendant un
trajet, quand un écran mural s'allume. Un arrêt dont le dernier relevé est plus
ancien que l'intervalle chaud est relevé tout de suite (dans la limite de 20 s
entre deux relevés d'un quai et du quota).

| Champ | Requis | Défaut | Rôle |
| --- | --- | --- | --- |
| `device_id` | oui | | Appareil(s) d'arrêt de l'intégration. |
| `minutes` | non | 30 | Durée, de 1 à 240 min ; `0` annule une surveillance en cours. |

Une nouvelle surveillance ne raccourcit pas une surveillance plus longue déjà
en cours. Elle compte aussi pour l'[apprentissage des habitudes](configuration.md#habitudes).

```yaml
actions:
  - action: idf_mobilite.watch
    data:
      device_id: 0123456789abcdef0123456789abcdef
      minutes: 20
```

## `idf_mobilite.reset_learning`

Efface les [habitudes apprises](configuration.md#habitudes) des arrêts donnés,
ou de tous les arrêts sans `device_id`. Aucune requête.

| Champ | Requis | Défaut | Rôle |
| --- | --- | --- | --- |
| `device_id` | non | tous les arrêts | Appareil(s) d'arrêt dont oublier les habitudes. |
