# Dépannage

## Les entités sont indisponibles

- **Clé refusée** : une notification de ré-authentification apparaît ; générer un
  nouveau jeton sur PRIM.
- **PRIM injoignable** : l'entrée réessaie d'elle-même ; la raison est dans
  *Paramètres → Système → Journaux*.
- **Un seul quai en erreur** : les autres restent affichés et l'attribut
  `errors` de l'entité « Prochain départ » dit lequel échoue.

## Aucun départ

Certains arrêts ne publient pas de temps réel à toute heure (nuit, ligne non
équipée). L'état est alors `unknown` et `departures` est vide. Vérifier
l'identifiant du quai dans les diagnostics (`monitoring_refs`).

## Pas de messages trafic

PRIM a déjà répondu 404 à `general-message` pour des lignes valides :
l'intégration bascule alors sur Navitia `line_reports`. Si les deux échouent,
les derniers messages connus sont conservés.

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
