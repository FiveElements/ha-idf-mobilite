# Installation

## Prérequis

- Home Assistant **2026.12.2** ou plus récent ;
- un compte sur [prim.iledefrance-mobilites.fr](https://prim.iledefrance-mobilites.fr)
  et un **jeton d'authentification** (rubrique « Mon jeton d'authentification ») ;
  le jeton donne accès aux API temps réel utilisées ici.

## Par HACS

1. HACS → *Intégrations* → menu ⋮ → *Dépôts personnalisés*.
2. Ajouter `https://github.com/FiveElements/ha-idf-mobilite`, catégorie *Integration*.
3. Installer **Île-de-France Mobilités (PRIM)** et redémarrer Home Assistant.

## Manuellement

Télécharger `idf_mobilite.zip` depuis la
[dernière version](https://github.com/FiveElements/ha-idf-mobilite/releases/latest),
le décompresser dans `/config/custom_components/idf_mobilite/` et redémarrer.

## Ajouter l'intégration

*Paramètres → Appareils et services → Ajouter une intégration →
Île-de-France Mobilités (PRIM)*, puis coller la clé API. Elle est vérifiée par un
appel réel à PRIM avant d'être enregistrée.

## Désinstaller

1. *Paramètres → Appareils et services → Île-de-France Mobilités (PRIM)* →
   menu ⋮ → **Supprimer** : les arrêts, appareils et entités disparaissent.
2. Dans HACS, supprimer l'intégration, puis redémarrer Home Assistant.
3. Si la clé n'est plus utilisée ailleurs, la révoquer sur le portail PRIM.
