# Configuration

## Clé API

| Champ | Rôle |
| --- | --- |
| Clé API | Jeton PRIM. Envoyé uniquement dans l'en-tête `apikey`, jamais dans une URL. |

La clé se change sans perdre les arrêts : menu ⋮ de l'entrée → **Reconfigurer**.
Si PRIM la refuse en cours de route (`stop-monitoring` en 401/403), Home
Assistant ouvre une **ré-authentification**. Une clé déjà utilisée par une autre
entrée est refusée.

## Ajouter un arrêt

Bouton **Ajouter un arrêt** sur la page de l'intégration.

1. **Recherche** : nom d'arrêt ou de gare (« Gare de Lyon »), ou identifiant :
   - `IDFM:12345` → quai `STIF:StopPoint:Q:12345:` ;
   - `IDFM:monomodalStopPlace:45102` → zone d'arrêt `STIF:StopArea:SP:45102:` ;
   - `STIF:StopPoint:Q:12345:` ou `STIF:StopArea:SP:45102:` tels quels (tout
     autre `STIF:…` est refusé) ;
   - la casse des préfixes est indifférente.

   Pour un identifiant, un premier appel `stop-monitoring` liste les lignes qui
   y passent : elles sont proposées dans le filtre et leurs messages suivis.
   Une zone d'arrêt (`SP`) qui ne renvoie aucun passage (métro, tram et bus
   répondent par quai) est remplacée par ses quais qui en ont (8 au plus,
   d'après le jeu open data `arrets`) ; la nuit, quand rien ne circule, la
   zone est gardée telle quelle. Les coordonnées des quais sont lues dans l'open
   data, sans clé ni quota PRIM. Avec la
   [synchronisation](#synchronisation-situationnelle) désactivée, rien de tout
   cela n'est envoyé : l'identifiant est gardé tel quel, sans lignes
   proposées ; seule la recherche par nom interroge l'open data.
2. **Choix** de l'arrêt parmi les résultats (nom, commune, modes, lignes).
3. **Réglages** :

| Champ | Rôle |
| --- | --- |
| Nom affiché | Nom de l'appareil et préfixe des entités. |
| Quais (directions) | Proposé quand l'arrêt a plusieurs quais. Sans sélection, tous sont suivis. |
| Lignes à afficher | Filtre ; sans sélection, toutes les lignes de l'arrêt. Les messages trafic suivent ce filtre. |
| Nombre de départs | Départs conservés dans l'attribut `departures` (1 à 30). |
| Trajet à pied depuis la maison | Section repliée, voir [Trajet à pied](#trajet-a-pied). |
| Collecte intelligente | Section repliée : entités de demande (« Actualiser souvent quand ») et zone de présence de l'arrêt, voir [Collecte intelligente](#collecte-intelligente). |

Un arrêt dont un quai est déjà suivi par un autre arrêt est refusé : ce quai
serait interrogé deux fois.

Un arrêt se modifie (nom, lignes, nombre de départs, trajet à pied, collecte) par
**Reconfigurer** sur sa sous-entrée, et se supprime de la même façon : son
appareil part avec lui.

## Trajet à pied

Section repliée des réglages d'un arrêt. Les arrêts ajoutés avant son
apparition l'ont, activée avec les valeurs par défaut : leurs coordonnées sont
lues une fois dans l'open data IDFM (réessai 15 min plus tard en cas d'échec,
le lendemain pour un quai inconnu) et enregistrées à la prochaine
reconfiguration.

| Champ | Défaut | Rôle |
| --- | --- | --- |
| Temps de marche et conseil de départ | activé | Crée les entités de marche de l'arrêt. |
| Point de départ | `zone.home` | Zone d'où l'on part (Maison, ou toute autre zone). |
| Méthode | Estimation | **Estimation** : distance à vol d'oiseau × facteur de détour, à la vitesse choisie. **Fixe** : le temps de marche saisi. |
| Temps de marche | vide | Minutes (1–120), requis par la méthode « Fixe ». |
| Vitesse de marche | 4,5 km/h | 2 à 8 km/h. |
| Facteur de détour | 1,3 | Distance par les rues ÷ distance à vol d'oiseau (1 à 2). |
| Marge | 2 min | Ajoutée à la marche : rejoindre le quai, acheter un titre (0 à 30). |
| Avertissement | 5 min | Avance de « Il est temps de partir » et de l'événement `leave_soon` (0 à 30 ; 0 : pas de `leave_soon`). |
| Lignes pour les alertes | toutes | Lignes prises en compte pour le prochain départ atteignable. |

**Confidentialité** : tout est calculé dans Home Assistant. Aucune coordonnée
(ni celle de la zone, ni celle des quais) n'est envoyée, publiée dans un
attribut, écrite dans les journaux ou incluse dans les diagnostics ; seules la
distance arrondie à 10 m et les minutes sont publiées. Les coordonnées des
quais sont gardées dans la sous-entrée (elles sont publiques) et masquées dans
les diagnostics. Un itinéraire piéton calculé par IDFM (Navitia `journeys`)
n'est pas proposé dans cette version.

## Options

| Option | Défaut | Plage | Effet |
| --- | --- | --- | --- |
| Départs | 60 s | 30–900 s | Un appel `stop-monitoring` **par quai** et par relevé, quand le prochain départ est proche. |
| Messages trafic | 300 s | 120–3600 s | Un seul téléchargement de l'info trafic **de tout le réseau**, partagé par tous les arrêts. |
| Interrogation adaptative | activée | | Relève moins souvent un quai dont le prochain départ est loin (5 min au-delà de 20 min, 15 min au-delà d'une heure ou sans départ). |
| Seuil de retard | 5 min | 1–30 min | Retard à partir duquel l'événement `departure_delayed` est émis, puis à chaque palier de cette taille. |
| Collecte | équilibré | économe, équilibré, réactif | Intervalles par niveau de collecte (voir [Collecte intelligente](#collecte-intelligente)). |
| Apprendre les habitudes | activé | | Retient localement les heures où les arrêts sont demandés, pour les actualiser à l'avance. |
| Zone de présence par défaut | Maison | une zone ou vide | Zone pré-remplie dans la section « Collecte intelligente » de chaque **nouvel** arrêt, et zone des arrêts ajoutés avant la collecte intelligente (sans cette section). La changer ne modifie pas un arrêt qui a déjà sa section : reconfigurer l'arrêt. Vide pour une entrée créée avant la collecte intelligente. |

Les quotas PRIM sont lus dans les réponses : les capteurs de l'appareil « API
PRIM » montrent ce qu'il reste, et une réparation prévient quand le quota ne
tiendra pas la journée. Sans interrogation adaptative, multipliez le nombre de
quais par le nombre de relevés quotidiens (1 440 à 60 s) pour vérifier qu'il
tient.

## Synchronisation situationnelle

L'intégration sert surtout **au moment de partir**. Le reste du temps, elle
peut ne rien demander du tout à PRIM. Trois entités de l'appareil « API PRIM »
de la clé règlent cela :

| Entité | Rôle |
| --- | --- |
| **Synchronisation** (liste) | `Désactivée`, `Permanente` ou `Pour une durée`. |
| **Durée de synchronisation** (nombre, configuration) | Durée appliquée par le bouton et par le choix « Pour une durée » : 90 min par défaut, de 5 à 720 min. |
| **Activer la synchronisation** (bouton) | Synchronise pour la durée réglée, à partir de maintenant. |
| **Fin de synchronisation** (horodatage) | Heure à laquelle une synchronisation pour une durée se désactive ; vide sinon. |

- **Permanente** : le fonctionnement habituel, réglé par la [collecte
  intelligente](#collecte-intelligente). C'est le mode d'une entrée existante
  après la mise à jour.
- **Pour une durée** : chaque arrêt est chaud jusqu'à l'heure de fin (sauf un
  arrêt dont l'interrupteur « Interrogation » est coupé, et sauf si
  l'interrogation est désactivée dans les options système : les arrêts sont
  alors « À la demande » et seuls `update_entity` et `refresh` relèvent),
  puis la synchronisation se désactive seule. Appuyer sur le bouton pendant
  une synchronisation en cours ne la raccourcit jamais et ne rétrograde pas
  une synchronisation permanente. Choisir « Pour une durée » dans la liste,
  en revanche, **remplace** l'heure de fin par maintenant + la durée réglée :
  ce choix peut raccourcir une synchronisation en cours.
- **Désactivée** : **aucune requête**, ni PRIM (départs, flux trafic, Navitia),
  ni open data (référentiel des lignes, coordonnées des quais), y compris au
  redémarrage de Home Assistant et au rechargement de l'entrée. Les noms et
  couleurs des lignes et la position des quais viennent alors du dernier
  référentiel enregistré. Les départs
  déjà connus restent affichés et recalculés chaque minute jusqu'à ce qu'ils
  soient passés ; les messages trafic gardent leur dernier état. Les arrêts
  sont « Suspendus » (raison `sync_off`), `homeassistant.update_entity` ne
  relève rien, [`idf_mobilite.refresh`](actions.md#idf_mobiliterefresh) est
  refusé (`sync_disabled`) et aucun événement n'est émis, sauf le
  `time_to_leave` d'un passage déjà averti par `leave_soon`, calculé
  depuis le dernier relevé (voir [Événements](entites.md#evenements)).
  Seule exception aux requêtes : dans l'assistant d'ajout d'un arrêt, la
  **recherche par nom** interroge l'open data IDFM (action explicite).
  Un arrêt saisi par identifiant est alors enregistré tel quel, sans appel
  `stop-monitoring` (ses lignes viennent ensuite des départs relevés), et
  la reconfiguration d'un arrêt n'envoie rien.

Le mode, l'heure de fin et la durée sont enregistrés aussitôt
(`.storage/idf_mobilite.<entrée>.sync`) et lus **avant** le premier relevé : une
entrée désactivée ne coûte aucune requête au démarrage, une synchronisation
pour une durée reprend jusqu'à son heure de fin, et une heure de fin passée
pendant l'arrêt de Home Assistant donne une synchronisation désactivée. Sans
fichier (première installation, mise à jour), la synchronisation est
permanente. Un fichier présent mais illisible (corrompu, d'une version plus
récente, mode inconnu, heure de fin sans fuseau ou à plus de 24 h) donne une
synchronisation **désactivée**, avec un avertissement dans le journal : mieux
vaut aucune requête qu'une synchronisation permanente imprévue.

À la reprise, les arrêts actifs sont relevés tout de suite (4 quais à la fois,
jamais en rafale) et l'info trafic est relue. Les événements reprennent sur ces
données fraîches : une perturbation commencée pendant la désactivation est
annoncée (`disruption_started`), pas un départ manqué pendant ce temps.

Piloter la synchronisation par automatisation : les actions
[`idf_mobilite.activate`](actions.md#idf_mobiliteactivate) et
[`idf_mobilite.deactivate`](actions.md#idf_mobilitedeactivate), le blueprint
[Synchro trajet IDF](blueprints.md#synchro-trajet-idf), ou un choix de la liste
« Synchronisation » (`select.select_option`). Voir aussi l'[exemple du
matin](exemples.md#synchroniser-le-matin-en-semaine).

## Collecte intelligente

Chaque arrêt a un **niveau de collecte**, recalculé à chaque plan à partir de
signaux de la maison, sans aucune requête :

| Niveau | Quand | Économe | Équilibré (défaut) | Réactif |
| --- | --- | --- | --- | --- |
| Chaud | trajet en cours ou imminent | intervalle Départs, 90 s au moins | intervalle Départs | moitié de l'intervalle Départs, 30 s au moins |
| Tiède | quelqu'un est dans la zone de présence, habitude moyenne, arrêt lu par une automatisation | 5 min | 2 min | 1 min |
| Froid | aucun signal actif | 15 min | 15 min | 5 min |
| Suspendu | synchronisation désactivée ; interrupteur « Interrogation » coupé ; en mode économe, personne dans la zone de présence et aucune habitude proche | jamais | jamais | jamais |
| À la demande | interrogation désactivée dans les options système | sur demande | sur demande | sur demande |

Un arrêt **sans aucun signal configuré** (ni entité de demande, ni zone de
présence, avec au moins une personne suivie) est relevé comme avant : chaud en
mode équilibré et réactif, froid en mode économe. À l'intérieur d'un niveau,
l'interrogation adaptative allonge encore l'intervalle d'un quai dont le
prochain départ est loin, et chaque intervalle varie de ±10 % pour ne pas
synchroniser les quais.

Les signaux, du plus fort au plus faible (la première règle qui s'applique
décide) :

1. **Synchronisation désactivée** : tous les arrêts de la clé sont suspendus
   (raison `sync_off`).
2. **Interrupteur « Interrogation » coupé** : suspendu, rien ne le rallume, pas
   même une demande explicite ou une surveillance.
3. **Synchronisation pour une durée** : chaud jusqu'à l'heure de fin (raison
   `sync`).
4. **Demande explicite** (`homeassistant.update_entity` sur une entité de
   l'arrêt, [`idf_mobilite.refresh`](actions.md#idf_mobiliterefresh) avec
   `device_id`) : relevé tout de suite, puis chaud 5 min (10 min en réactif).
5. **Surveillance** ([`idf_mobilite.watch`](actions.md#idf_mobilitewatch)) :
   chaud pendant la durée demandée.
6. **Entités de demande** de l'arrêt (section « Collecte intelligente » de
   l'arrêt) : planning, interrupteur, `input_boolean`, capteur binaire,
   calendrier ou minuteur. Tant que l'une est active (`on`, minuteur
   `active`), l'arrêt est chaud. Une entité indisponible compte comme
   inactive. Contrairement à l'interrupteur « Interrogation », une entité de
   demande éteinte ne coupe pas l'arrêt : il redevient tiède ou froid.
7. **Habitude** apprise (voir plus bas) : chaud à l'heure habituelle, et à
   l'avance (au moins le temps de marche + 5 min).
8. **Présence** : quelqu'un dans la zone de présence de l'arrêt (pour un
   arrêt ajouté avant la collecte intelligente, la zone par défaut des
   options) → tiède. La zone est ignorée tant qu'aucune
   personne (`person.*`) n'a d'état connu.
9. **Automatisation** activée qui lit une entité ou l'appareil de l'arrêt :
   tiède au moins.

Le capteur « Niveau de collecte » de l'arrêt (diagnostic) montre le niveau, sa
raison (`reason`), l'intervalle, le prochain relevé et la fraîcheur des
données ; « Intervalle de relevé » (désactivé par défaut) donne l'intervalle
en secondes. L'appareil « API PRIM » compte les **requêtes du jour** et les
**requêtes économisées** par rapport à un relevé fixe de tous les quais.

L'info trafic suit le niveau le plus haut des arrêts de l'entrée : intervalle
des messages tel quel quand un arrêt est chaud, multiplié ensuite (×2 tiède et
×6 froid en équilibré), et plus aucun téléchargement quand tous les arrêts sont
suspendus.

Garanties inchangées : jamais de rafale (4 relevés au plus par réveil, les
autres étalés), une réponse 429 ne bloque que son API, un quai en erreur ne
vide pas le tableau, `update_entity` relève toujours (sauf moins de 20 s
après le relevé précédent du même quai, 60 s quand le quota est fortement
dégradé, un arrêt coupé ou une synchronisation
désactivée). Quand le quota journalier ne tiendrait
pas, les niveaux sont dégradés dans l'ordre : froid suspendu, tiède allongé,
chaud allongé (3 min au plus), tiède suspendu, puis tout est étiré.

### Habitudes

Avec **Apprendre les habitudes** (activé par défaut), l'intégration retient les
quarts d'heure de la semaine où un arrêt est demandé : demande explicite,
surveillance, entité de demande qui s'active, départ de la zone de présence.
Un quart d'heure compte après 3 jours distincts (le même jour de la semaine,
ou les jours de semaine / de week-end ensemble) ; le poids d'un jour est divisé
par deux tous les 28 jours. Il faut donc une à deux semaines avant qu'une
habitude rende un arrêt chaud.

Seuls des numéros de quart d'heure, des poids et des dates sont enregistrés,
dans `.storage/idf_mobilite.<entrée>.habits`, sur cette instance seulement :
rien n'est envoyé ni publié, et les diagnostics n'en donnent qu'un résumé.
[`idf_mobilite.reset_learning`](actions.md#idf_mobilitereset_learning) efface
les habitudes d'un arrêt ou de tous ; désactiver l'option efface le fichier.

### Au démarrage

Les tableaux sont enregistrés (`.storage/idf_mobilite.<entrée>.collector`,
toutes les 2 min au plus et à l'arrêt) et réaffichés au redémarrage s'ils ont
moins de 30 min (fraîcheur `restored`) : pas de rafale de requêtes au
démarrage, chaque quai reprend son propre calendrier, étalé sur 30 s. Avec
l'interrogation désactivée dans les options système, un tableau réaffiché n'est
pas relevé au démarrage : il attend la première demande. Avec la
synchronisation désactivée, rien n'est relevé.

### Non proposé : signal des tableaux de bord affichés

Rendre un arrêt chaud quand une carte est à l'écran demanderait aux cartes
d'appeler Home Assistant (abonnement websocket). Les cartes ne font aucun appel
et ne lisent que les attributs : ce signal n'est pas proposé. Pour un écran
mural, une entité de demande (planning, présence d'un écran allumé) fait le
même effet.

## Couper l'interrogation d'un arrêt

L'interrupteur **Interrogation** de chaque arrêt (catégorie configuration)
arrête ses relevés sans toucher aux autres arrêts : ses départs restent
affichés jusqu'à ce qu'ils soient passés, ses entités restent disponibles,
l'attribut `polling` passe à `false` et l'arrêt n'émet plus d'événement.
L'état est conservé au redémarrage et lu **avant** le premier relevé : un arrêt
coupé ne coûte aucune requête au démarrage. Rallumé, cet arrêt seul est relevé
aussitôt (rien si la synchronisation est désactivée). Ni une demande explicite
(`update_entity`, `refresh`) ni une surveillance ne relèvent un arrêt coupé. Usage : couper les arrêts la nuit ou le week-end par automatisation
(voir les [exemples](exemples.md#couper-un-arret-la-nuit)).

## Piloter les relevés par automatisation

Menu ⋮ de l'entrée → *Options système* → décocher **Activer l'interrogation**
arrête tous les relevés automatiques (l'attribut `polling` passe à `false`).
Une automatisation décide alors quand relever, par exemple seulement le matin
en semaine. La [synchronisation situationnelle](#synchronisation-situationnelle)
fait le plus souvent mieux : elle coupe aussi l'info trafic et l'open data, et
garde la collecte intelligente pendant le trajet. En interrogation désactivée :

- `homeassistant.update_entity` sur une entité d'arrêt relève tous les quais de
  l'entrée (en mode actif, seulement ceux de l'arrêt) ;
- sur « Messages trafic » ou « Perturbation », il relève l'info trafic ;
- l'action [`idf_mobilite.refresh`](actions.md#idf_mobiliterefresh) relève
  tout, avec un délai minimal de 20 s entre deux relevés ;
- une demande sur les départs relit aussi l'info trafic quand elle est due.

Le prochain départ et les minutes restantes continuent d'être recalculés chaque
minute à partir du dernier relevé. Le niveau de collecte de chaque arrêt est
alors « À la demande ».

La collecte intelligente fait souvent le même travail sans automatisation : une
entité de demande (planning des trajets) ou une zone de présence par arrêt.
Quand une entrée en interrogation désactivée reçoit au moins 30 demandes sur
3 jours différents en une semaine (seuls les relevés effectivement envoyés
comptent), une **réparation** le propose. La corriger offre deux choix :
désactiver la synchronisation (puis l'activer par automatisation au moment des
trajets), ou choisir un mode de collecte et une zone de présence ; les deux
réactivent l'interrogation. L'ignorer ne change rien.
