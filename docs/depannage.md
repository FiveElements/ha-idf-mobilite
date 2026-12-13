# Dépannage

## Les entités sont indisponibles

- **Clé refusée** : une notification de ré-authentification apparaît ; générer un
  nouveau jeton sur PRIM.
- **PRIM injoignable** : les départs du dernier relevé réussi restent affichés
  (ceux qui ne sont pas encore passés) pendant 30 min ; au-delà, ou s'il n'y a
  jamais eu de relevé réussi, les entités deviennent indisponibles et l'entrée
  réessaie d'elle-même. La raison est dans *Paramètres → Système → Journaux*.
- **Un quai en erreur** : ses derniers départs à venir restent affichés, les
  autres quais sont à jour, et l'attribut `errors` de l'entité « Prochain
  départ » nomme le quai (`STIF:StopPoint:Q:…: stop-monitoring: HTTP 500`).
  `last_update` est alors l'heure du plus ancien relevé affiché.
- **Quota épuisé (HTTP 429)** : seule l'API concernée est suspendue (le délai
  `Retry-After` de PRIM est respecté), le tableau reste affiché. Voir
  [Quotas](#quotas).

## Rien n'est actualisé

La [synchronisation](configuration.md#synchronisation-situationnelle) de la clé
est peut-être désactivée : liste « Synchronisation » de l'appareil « API PRIM »
sur « Désactivée », attribut `sync_mode` à `off`, niveau de collecte
« Suspendu » avec la raison `sync_off`. C'est voulu : aucune requête n'est
envoyée, `idf_mobilite.refresh` est refusé (`sync_disabled`) et aucun
événement n'est émis. Choisir « Permanente », appuyer sur « Activer la
synchronisation » ou appeler `idf_mobilite.activate`. Une synchronisation
« Pour une durée » se désactive seule à l'heure donnée par « Fin de
synchronisation ». Si le journal contient « Sync state unreadable: the sync
starts off », le fichier d'état de la synchronisation était illisible : elle
démarre désactivée par prudence ; la réactiver suffit à le réécrire.

## Clé révoquée pendant que la synchronisation est désactivée

Synchronisation désactivée, rien n'est envoyé à PRIM, pas même au démarrage :
une clé révoquée ou expirée entre-temps n'est donc vue qu'au premier relevé
après la réactivation. Ce relevé reçoit un refus (401/403) de
`stop-monitoring` et la notification de ré-authentification apparaît
aussitôt ; saisir le nouveau jeton.

## Aucun départ

Certains arrêts ne publient pas de temps réel à toute heure (nuit, ligne non
équipée). L'état est alors `unknown` et `departures` est vide. Vérifier
l'identifiant du quai dans les diagnostics (`monitoring_refs`).

## Pas d'heure de départ à pied

Les entités de marche sont `unknown` et `errors` de « Prochain départ »
l'explique :

- `walk: origin unavailable` : la zone de départ n'existe pas ou n'a pas de
  coordonnées (zone supprimée, renommée). Choisir une autre zone dans la
  reconfiguration de l'arrêt.
- `walk: stop coordinates unknown` : l'open data IDFM ne donne pas la position
  des quais (arrêt saisi par un identifiant inconnu du jeu `arrets-lignes`),
  ou n'a pas répondu (réessai 15 min plus tard). La méthode « Fixe » ne demande
  aucune coordonnée. Une position trouvée est enregistrée : avec la
  synchronisation désactivée, seul un arrêt dont aucune position n'a encore
  été trouvée reste dans ce cas, jusqu'à la réactivation.

## Lignes affichées par leur identifiant, en gris

`line_label` vaut l'identifiant de la ligne (`C01742`), `color` vaut
`#6E6E6E` et `network` est vide : le référentiel des lignes de l'open data
n'est pas encore connu pour cette ligne. Il est enregistré à chaque
téléchargement et relu au démarrage ; avec la synchronisation désactivée, une
ligne jamais vue auparavant attend sa réactivation. Les diagnostics
(`reference`) donnent la date du dernier enregistrement, le nombre de lignes
connues et les lignes absentes du référentiel.

« Prochain départ atteignable » est aussi `unknown` quand aucun passage n'est
encore attrapable à pied (tous trop proches, ou hors des « Lignes pour les
alertes »).

## Quotas

Les capteurs de l'appareil « API PRIM » donnent le quota restant du jour par
API (ceux de Navitia et de l'info trafic réseau sont désactivés par défaut).

- **Réparation « Quota PRIM bientôt épuisé »** : moins de 10 % du quota restant,
  un rythme qui ne tiendrait pas jusqu'au renouvellement, ou un quota du jour
  déjà épuisé (PRIM refuse alors l'API jusqu'au renouvellement ; l'intégration
  réessaie seule après 15 min, 30 min, 1 h puis 2 h, les autres API
  continuent, et l'attribut `exhausted` du capteur de quota passe à `true`).
  Les intervalles sont déjà allongés d'eux-mêmes ; passer en collecte économe,
  réduire le nombre de quais ou allonger les intervalles dans les options.
  Elle disparaît au-delà de 20 %. L'ancienne réparation « Quota PRIM épuisé »,
  qui ne proposait rien de plus, n'existe plus : un avertissement est écrit
  une fois dans le journal.
- **Réparation « Laisser l'intégration choisir quand interroger PRIM »** : proposée à une entrée
  dont l'interrogation est désactivée et pilotée par automatisation (au moins
  30 relevés effectivement envoyés sur 3 jours en une semaine). La corriger
  propose soit de désactiver la synchronisation (à activer ensuite au moment
  des trajets), soit de choisir un mode et une zone de présence ; les deux
  réactivent l'interrogation.
- Les quotas s'appliquent par clé, toutes entrées confondues. Les diagnostics
  (`quota`) montrent l'état de chaque API.

## Un arrêt est peu actualisé

Le capteur « Niveau de collecte » de l'arrêt (diagnostic) dit pourquoi
(attribut `reason`) :

- `none` : des signaux sont configurés mais aucun n'est actif, l'arrêt est
  froid (15 min). Ajouter une entité de demande, ou appeler
  [`idf_mobilite.watch`](actions.md#idf_mobilitewatch) avant de partir.
- `idle` (mode économe) : personne dans la zone de présence et aucune habitude
  proche ; l'arrêt dort jusqu'au retour de quelqu'un ou à une demande.
- `quota` : le quota du jour ne tiendrait pas, les niveaux bas sont suspendus
  ou allongés (voir [Quotas](#quotas)).
- `switch` : l'interrupteur « Interrogation » de l'arrêt est coupé.
- `sync_off` : la synchronisation de la clé est désactivée (voir
  [Rien n'est actualisé](#rien-nest-actualise)).
- `manual` : l'interrogation est désactivée dans les options système ; seuls
  `update_entity` et `refresh` relèvent.

Une zone de présence n'a d'effet que si au moins une personne (`person.*`) a
un état connu. Les habitudes demandent une à deux semaines avant de rendre un
arrêt chaud. Les diagnostics (`collector`) donnent le niveau de chaque arrêt,
le plan de chaque quai et un résumé des signaux (jamais qui est où).

## Pas de messages trafic

L'info trafic vient d'un flux réseau unique (`disruptions_bulk`). S'il échoue,
l'erreur figure dans `errors` de « Prochain départ » (`disruptions_bulk: …`) et
les derniers messages restent affichés ; un flux qui n'a pas été relu depuis
plus de 30 min alors que la synchronisation est active ajoute
`disruptions_bulk: stale` ; au-delà de 30 min sans flux,
l'intégration interroge Navitia `line_reports` ligne par ligne, à débit limité.
Une clé refusée par ce flux ou par Navitia (401/403) ne déclenche pas de
ré-authentification : seul `stop-monitoring` en décide. Les diagnostics
(`traffic_feed`, `messages`) indiquent la source utilisée.

Les messages qui ne concernent qu'un arrêt (sortie fermée, ascenseur en panne
dans une gare desservie par la ligne) ne sont pas affichés comme messages de la
ligne : ils ne disent rien du trafic.

## Journaux détaillés

```yaml
logger:
  logs:
    custom_components.idf_mobilite: debug
```

Les journaux ne contiennent jamais la clé. Pour un rapport de bug, joindre les
**diagnostics** (menu ⋮ de l'entrée → *Télécharger les diagnostics*) : la clé y
est masquée, mais les noms d'arrêts y figurent.

## Limites connues

- Pas de calcul d'itinéraire : l'intégration affiche les passages à un arrêt,
  et le temps de marche est une estimation à vol d'oiseau corrigée d'un
  facteur de détour (ou un temps fixe saisi).
- Origine du trajet à pied : une zone, pas une personne qui se déplace.
- Après un redémarrage, un événement déjà émis n'est pas réémis : les annonces
  sont enregistrées (7 jours au plus). Une surveillance en cours, elle, est
  perdue (voir plus bas).
- Une surveillance (`watch`) en cours ne survit pas à un redémarrage ; une
  synchronisation pour une durée, si.
- Synchronisation désactivée, l'assistant d'ajout d'un arrêt n'envoie que la
  recherche par nom à l'open data (action explicite) : un arrêt saisi par
  identifiant est enregistré sans ses lignes, et la reconfiguration n'envoie
  rien. Si l'entrée n'est pas chargée (en erreur), l'assistant interroge
  PRIM et l'open data comme avant.
- Les messages trafic concernent une ligne ou un arrêt suivi, pas un quai précis.
- Le compte à rebours des entités est recalculé chaque minute ; les cartes le
  recalculent côté navigateur à la seconde.
- Les quotas PRIM s'appliquent par clé, toutes entrées confondues.
- La collecte intelligente ne voit pas les tableaux de bord ouverts : les
  cartes ne font aucun appel. Un écran mural se signale par une entité de
  demande ou l'action `watch`.
- Les habitudes sont apprises par quart d'heure de la semaine ; un horaire qui
  change chaque semaine n'en devient pas une.
