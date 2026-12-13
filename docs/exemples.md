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

## Partir à pied à temps

Avec le [blueprint « Alerte de départ IDF »](blueprints.md) rien n'est à
écrire. À la main, sur l'événement de l'arrêt (`event.<arrêt>_evenements`) :

```yaml
triggers:
  - trigger: state
    entity_id: event.gare_de_lyon_evenements
    not_from: [unavailable, unknown]
    not_to: [unavailable, unknown]
conditions:
  - condition: template
    value_template: >
      {{ trigger.to_state.attributes.event_type == 'time_to_leave' }}
actions:
  - action: notify.mobile_app_telephone
    data:
      title: Il est temps de partir
      message: >
        {{ trigger.to_state.attributes.line }} vers
        {{ trigger.to_state.attributes.destination }} à
        {{ trigger.to_state.attributes.departure_time }}
        ({{ trigger.to_state.attributes.walk_time }} min à pied)
```

Ou avec un déclencheur horaire sur l'heure de départ conseillée, ici 3 min
avant :

```yaml
triggers:
  - trigger: time
    at:
      entity_id: sensor.gare_de_lyon_heure_de_depart_conseillee
      offset: "-00:03:00"
```

## Départ supprimé

```yaml
triggers:
  - trigger: state
    entity_id: event.gare_de_lyon_evenements
    not_from: [unavailable, unknown]
    not_to: [unavailable, unknown]
conditions:
  - condition: template
    value_template: >
      {{ trigger.to_state.attributes.event_type == 'departure_cancelled' }}
actions:
  - action: notify.mobile_app_telephone
    data:
      message: >
        {{ trigger.to_state.attributes.line }} vers
        {{ trigger.to_state.attributes.destination }} supprimé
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

## Synchroniser le matin en semaine

Ne rien demander à PRIM en dehors des trajets : la
[synchronisation](configuration.md#synchronisation-situationnelle) est
désactivée (liste « Synchronisation » de l'appareil « API PRIM » sur
« Désactivée »), puis une automatisation l'active de 7 h 15 à 9 h en semaine.
Elle se désactive seule à 9 h. Le blueprint
[Synchro trajet IDF](blueprints.md#synchro-trajet-idf) fait la même chose.

```yaml
triggers:
  - trigger: time
    at: "07:15:00"
  # Redémarrage pendant la plage : la synchronisation reprend.
  - trigger: homeassistant
    event: start
conditions:
  - condition: time
    after: "07:15:00"
    before: "09:00:00"
    weekday: [mon, tue, wed, thu, fri]
actions:
  - action: idf_mobilite.activate
    data:
      config_entry_id: 0123456789abcdef0123456789abcdef
      until: "09:00"
```

Synchroniser à la demande, par exemple depuis un bouton de tableau de bord : le
bouton « Activer la synchronisation » de l'appareil « API PRIM » synchronise
pour la « Durée de synchronisation » réglée (90 min par défaut).

## Couper un arrêt la nuit

Économiser le quota : couper l'interrogation de 23 h à 6 h.

```yaml
triggers:
  - trigger: time
    at: "23:00:00"
    id: "off"
  - trigger: time
    at: "06:00:00"
    id: "on"
actions:
  - action: "switch.turn_{{ trigger.id }}"
    target:
      entity_id: switch.gare_de_lyon_interrogation
```

## Actualiser pendant les trajets, sans automatisation

Avec la synchronisation permanente, plutôt que de relever par automatisation, donner à
l'arrêt une **entité de demande** (section « Collecte intelligente » de l'arrêt,
voir [Configuration](configuration.md#collecte-intelligente)), par exemple un
planning `schedule.trajets_du_matin` actif de 7 h à 9 h en semaine : l'arrêt est
chaud pendant le planning, sans une ligne de YAML. Le reste du temps, il est
tiède tant que quelqu'un est dans sa zone de présence (la zone « Maison » est
pré-remplie pour un nouvel arrêt), froid sinon ; vider la zone de présence de
l'arrêt pour qu'il soit froid hors du planning.

## Surveiller un arrêt avant de partir

Garder un arrêt chaud 20 min quand l'écran de l'entrée s'allume :

```yaml
triggers:
  - trigger: state
    entity_id: binary_sensor.ecran_entree
    to: "on"
actions:
  - action: idf_mobilite.watch
    data:
      device_id: 0123456789abcdef0123456789abcdef
      minutes: 20
```

## Prochains départs dans un script

```yaml
actions:
  - action: idf_mobilite.get_departures
    data:
      device_id: 0123456789abcdef0123456789abcdef
      lines: [RER A]
      limit: 3
    response_variable: reponse
  - action: notify.mobile_app_telephone
    data:
      message: >
        {% for d in reponse.stops[0].departures %}
        {{ d.line_label }} {{ d.destination }} dans {{ d.minutes }} min
        {% endfor %}
```

## Tableau de bord

Avec les [cartes IDFM](https://fiveelements.github.io/ha-idf-mobilite-cards/) :

```yaml
type: custom:idf-mobilite-board-card
entities:
  - sensor.gare_de_lyon_prochain_depart
```
