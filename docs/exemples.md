# Exemples

## Notification avant le départ

```yaml
triggers:
  - trigger: numeric_state
    entity_id: sensor.gare_de_lyon_minutes_avant_depart
    below: 6
conditions:
  - condition: time
    after: "07:30:00"
    before: "08:30:00"
    weekday: [mon, tue, wed, thu, fri]
actions:
  - action: notify.mobile_app_telephone
    data:
      message: >
        {{ state_attr('sensor.gare_de_lyon_minutes_avant_depart', 'line') }}
        vers {{ state_attr('sensor.gare_de_lyon_minutes_avant_depart', 'destination') }}
        dans {{ states('sensor.gare_de_lyon_minutes_avant_depart') }} min
```

## Alerte perturbation

```yaml
triggers:
  - trigger: state
    entity_id: binary_sensor.gare_de_lyon_perturbation
    to: "on"
actions:
  - action: notify.mobile_app_telephone
    data:
      title: Perturbation
      message: >
        {{ state_attr('binary_sensor.gare_de_lyon_perturbation', 'titles') | join(' · ') }}
```

## Tableau de bord

Avec les [cartes IDFM](https://fiveelements.github.io/ha-idf-mobilite-cards/) :

```yaml
type: custom:idf-mobilite-board-card
entities:
  - sensor.gare_de_lyon_prochain_depart
```
