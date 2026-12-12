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
   data, sans clé ni quota PRIM.
2. **Choix** de l'arrêt parmi les résultats (nom, commune, modes, lignes).
3. **Réglages** :

| Champ | Rôle |
| --- | --- |
| Nom affiché | Nom de l'appareil et préfixe des entités. |
| Quais (directions) | Proposé quand l'arrêt a plusieurs quais. Sans sélection, tous sont suivis. |
| Lignes à afficher | Filtre ; sans sélection, toutes les lignes de l'arrêt. Les messages trafic suivent ce filtre. |
| Nombre de départs | Départs conservés dans l'attribut `departures` (1 à 30). |
| Trajet à pied depuis la maison | Section repliée, voir [Trajet à pied](#trajet-a-pied). |

Un arrêt dont un quai est déjà suivi par un autre arrêt est refusé : ce quai
serait interrogé deux fois.

Un arrêt se modifie (nom, lignes, nombre de départs, trajet à pied) par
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

Les quotas PRIM sont lus dans les réponses : les capteurs de l'appareil « API
PRIM » montrent ce qu'il reste, et une réparation prévient quand le quota ne
tiendra pas la journée. Sans interrogation adaptative, multipliez le nombre de
quais par le nombre de relevés quotidiens (1 440 à 60 s) pour vérifier qu'il
tient.

## Couper l'interrogation d'un arrêt

L'interrupteur **Interrogation** de chaque arrêt (catégorie configuration)
arrête ses relevés sans toucher aux autres arrêts : ses départs restent
affichés jusqu'à ce qu'ils soient passés, ses entités restent disponibles,
l'attribut `polling` passe à `false` et l'arrêt n'émet plus d'événement.
L'état est conservé au redémarrage et lu **avant** le premier relevé : un arrêt
coupé ne coûte aucune requête au démarrage. Rallumé, l'arrêt est relevé
aussitôt. Usage : couper les arrêts la nuit ou le week-end par automatisation
(voir les [exemples](exemples.md#couper-un-arret-la-nuit)).

## Piloter les relevés par automatisation

Menu ⋮ de l'entrée → *Options système* → décocher **Activer l'interrogation**
arrête tous les relevés automatiques (l'attribut `polling` passe à `false`).
Une automatisation décide alors quand relever, par exemple seulement le matin
en semaine (voir les [exemples](exemples.md#releves-a-la-demande)) :

- `homeassistant.update_entity` sur une entité d'arrêt relève tous les quais ;
- sur « Messages trafic » ou « Perturbation », il relève l'info trafic ;
- l'action [`idf_mobilite.refresh`](actions.md#idf_mobiliterefresh) relève
  tout, avec un délai minimal de 20 s entre deux relevés.

Le prochain départ et les minutes restantes continuent d'être recalculés chaque
minute à partir du dernier relevé.
