# Blueprints

Trois blueprints d'automatisation sont livrés dans le dépôt
(`blueprints/automation/idf_mobilite/`). Ils désignent l'arrêt par son
**appareil** et s'appuient sur les [événements](entites.md#evenements) de
l'intégration (type `idf_mobilite_event` sur le bus) : aucun identifiant
d'entité à recopier, quelle que soit la langue. Ils demandent Home Assistant
2026.12.2 ou plus récent, et leur sélecteur d'appareil ne propose que les
arrêts (pas l'appareil « API PRIM »).

## Alerte de départ IDF

[![Importer le blueprint](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/create-link/?redirect=blueprint_import&blueprint_url=https%3A%2F%2Fraw.githubusercontent.com%2FFiveElements%2Fha-idf-mobilite%2Fmain%2Fblueprints%2Fautomation%2Fidf_mobilite%2Falerte_depart.yaml)

Prévient quand il est temps de partir à pied, d'après le temps de marche
calculé par l'intégration. Le [trajet à pied](configuration.md#trajet-a-pied)
de l'arrêt doit être activé, et la clé
[synchronisée](configuration.md#synchronisation-situationnelle) au moment du
trajet (aucun événement n'est émis quand la synchronisation est désactivée).

| Entrée | Défaut | Rôle |
| --- | --- | --- |
| Arrêt | | Appareil de l'arrêt. |
| Avance (minutes) | 0 | 0 : à l'heure de départ conseillée (`time_to_leave`). Plus : autant de minutes avant, au plus tôt à l'« Avertissement » de l'arrêt (`leave_soon`, puis attente). |
| Ligne | toutes | Indice (`T9`, `RER Z`), nom de ligne ou identifiant IDFM (`C09001`), casse indifférente. |
| Destination | toutes | Partie du nom de la destination. |
| Jours | tous | Jours où l'alerte est active. |
| Conditions (planning, présence) | aucune | Entités qui doivent être `on` ou `home` : planning, personne, interrupteur virtuel… |
| Cibles de notification | aucune | Entités `notify` (`notify.send_message`). |
| Autres actions | aucune | Actions en plus (service `notify.mobile_app_…`, annonce vocale…), avec les variables `title` et `message`. |

Message : « T9 vers Terminus Nord à 08:20 : 8 min à pied, partez maintenant. »
Avec une avance, il donne le temps qui reste vraiment : « partez dans 5 min »
(le plus petit de l'avance et du « Partir dans » du passage), ou « partez
maintenant » quand il ne reste rien.

L'événement est émis une fois **pour chaque passage** à venir, pas seulement
pour le prochain atteignable : filtrée sur un bus, l'alerte se déclenche pour
lui même si un tram part avant (dans la limite des « Lignes pour les alertes »
de l'arrêt, quand elles sont choisies). Un retard du même passage ne relance
pas l'alerte. Avec une avance non nulle, l'alerte part au plus tôt à
l'« Avertissement » réglé dans l'arrêt (5 min par défaut) : pour une avance de
10 min, réglez l'avertissement à 10 min ou plus. Un passage apparu
directement à son heure de départ (pas de `leave_soon` avant) déclenche quand
même l'alerte, avec « partez maintenant ».

Avec une avance, l'alerte attend le `time_to_leave` du même passage (même
arrêt, même course, même heure théorique) au plus jusqu'à l'heure prévue : si
le bus est annoncé plus tôt entre-temps, l'alerte part aussitôt avec
« partez maintenant », une seule fois. Un passage avancé **après** l'envoi de
l'alerte donne un second message « partez maintenant ». Un `time_to_leave`
rattrapé (`late`, l'heure conseillée est passée entre deux relevés) est aussi
annoncé.

Une automatisation qui lit un arrêt le rend au moins tiède (voir [Collecte
intelligente](configuration.md#collecte-intelligente)) : avec la
synchronisation permanente, l'arrêt d'une alerte de départ activée est relevé
toutes les 2 min au moins (mode équilibré), même hors des jours choisis.

Autre approche, sans blueprint : un déclencheur horaire sur le capteur « Heure
de départ conseillée » avec un décalage (voir les [exemples](exemples.md#partir-a-pied-a-temps)).

## Alerte perturbation avant trajet

[![Importer le blueprint](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/create-link/?redirect=blueprint_import&blueprint_url=https%3A%2F%2Fraw.githubusercontent.com%2FFiveElements%2Fha-idf-mobilite%2Fmain%2Fblueprints%2Fautomation%2Fidf_mobilite%2Falerte_perturbation.yaml)

Prévient au **début** et à la **fin** d'une perturbation d'une ligne de
l'arrêt, seulement pendant la plage horaire du trajet.

| Entrée | Défaut | Rôle |
| --- | --- | --- |
| Arrêt | | Appareil de l'arrêt. |
| Ligne surveillée | toutes | Indice (`T9`, `RER Z`) ou identifiant IDFM, casse indifférente. |
| Début / fin de la plage | 06:30 – 09:30 | Plage horaire du trajet. |
| Synchroniser pendant la plage | non | Active la [synchronisation](configuration.md#synchronisation-situationnelle) de la clé de l'arrêt du début à la fin de la plage (`idf_mobilite.activate`), y compris après un redémarrage pendant la plage. |
| Jours | tous | Jours où l'alerte est active. |
| Cibles de notification | aucune | Entités `notify`. |
| Autres actions | aucune | Actions en plus, avec `title` et `message`. |

Une perturbation qui disparaît pendant une panne de l'info trafic n'est pas
annoncée comme terminée.

## Synchro trajet IDF

[![Importer le blueprint](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/create-link/?redirect=blueprint_import&blueprint_url=https%3A%2F%2Fraw.githubusercontent.com%2FFiveElements%2Fha-idf-mobilite%2Fmain%2Fblueprints%2Fautomation%2Fidf_mobilite%2Fsynchro_trajet.yaml)

Active la [synchronisation](configuration.md#synchronisation-situationnelle)
d'une clé pendant la plage horaire d'un trajet ; elle se désactive seule à la
fin de la plage. Le reste du temps, avec la synchronisation désactivée, aucune
requête n'est envoyée.

| Entrée | Défaut | Rôle |
| --- | --- | --- |
| Clé API | | Entrée de l'intégration à synchroniser. |
| Arrêts du trajet | aucun | Facultatif : ces arrêts sont aussi [surveillés](actions.md#idf_mobilitewatch) jusqu'à la fin de la plage. |
| Début / fin de la plage | 07:15 – 09:00 | Plage horaire du trajet. |
| Jours | du lundi au vendredi | Jours où la plage s'applique. |

Un redémarrage de Home Assistant pendant la plage relance la synchronisation
jusqu'à la fin de la plage (elle est aussi enregistrée et reprend seule). Un
redémarrage dans la dernière minute de la plage ne lève pas d'erreur : rien
n'est activé une fois la fin passée.

## Installation manuelle

Sans le bouton : copier les fichiers YAML dans
`config/blueprints/automation/idf_mobilite/` puis recharger les automatisations.
