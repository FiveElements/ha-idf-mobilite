# Actions

L'intégration enregistre deux actions, utilisables dans les automatisations,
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
`stop-monitoring` par quai).

| Champ | Requis | Défaut | Rôle |
| --- | --- | --- | --- |
| `config_entry_id` | non | toutes les entrées chargées | Entrée (clé API) à actualiser. |
| `include_messages` | non | `false` | Relit aussi l'info trafic ; le flux réseau partagé n'est retéléchargé que s'il est dû. |

Garde-fous de quota, sous forme d'erreurs traduites :

- **moins de 20 s** après le dernier relevé : refusé (`refresh_too_soon`) ;
  une automatisation en boucle ne peut pas dépasser trois relevés par minute ;
- pendant une **pause demandée par PRIM** (réponse 429 sur les départs) :
  refusé (`rate_limited`), avec l'heure de reprise.

Un arrêt dont l'[interrupteur d'interrogation](configuration.md#couper-linterrogation-dun-arret)
est coupé n'est pas relevé.
