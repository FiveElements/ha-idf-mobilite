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
- **Quota épuisé (HTTP 429)** : les relevés sont suspendus 2 min, le tableau
  reste affiché.

## Aucun départ

Certains arrêts ne publient pas de temps réel à toute heure (nuit, ligne non
équipée). L'état est alors `unknown` et `departures` est vide. Vérifier
l'identifiant du quai dans les diagnostics (`monitoring_refs`).

## Pas de messages trafic

PRIM a déjà répondu 404 à `general-message` pour des lignes valides :
l'intégration bascule alors sur Navitia `line_reports`. Si les deux échouent,
les derniers messages connus sont conservés (tant qu'ils sont valides) et
l'erreur figure dans `errors` sous l'identifiant de la ligne. Une clé refusée
par l'API des messages seule (401/403) ne déclenche pas de ré-authentification :
seul `stop-monitoring` en décide.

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

- Pas de calcul d'itinéraire : l'intégration affiche les passages à un arrêt.
- Les messages trafic concernent une ligne entière, pas un quai précis.
- Le compte à rebours des entités suit l'intervalle de relevé ; les cartes le
  recalculent côté navigateur.
- Les quotas PRIM s'appliquent par clé, toutes entrées confondues.
