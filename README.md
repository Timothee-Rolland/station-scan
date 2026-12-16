# Station de scan des œuvres

Petit serveur qui tourne sur le Raspberry Pi de l'atelier. Cécile remplit la fiche de l'œuvre
sur son iPhone (ou l'iPad, ou un Mac), scanne sur l'Epson WF-7840, vérifie l'image et valide.
Le Pi range l'original, fabrique les versions web et tient le catalogue.

## Essayer sans matériel (Mac)

Le plus simple : `./essayer.sh`. Il installe ce qu'il faut, lance l'appli et récupère tout seul
les nouveautés de GitHub toutes les 15 secondes ; l'appli se relance d'elle-même.

Ou à la main :

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
STATION_DATA=/tmp/atelier .venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Ouvrir http://localhost:8000, ou depuis l'iPhone sur le même Wi-Fi : http://<nom-du-mac>.local:8000.
Le mode `simulation` (par défaut) fabrique de fausses œuvres à la place de l'imprimante.

Tests : `.venv/bin/pip install pytest httpx && .venv/bin/python -m pytest -q`

## Comment ça marche

| Écran | Ce que fait Cécile |
|---|---|
| Accueil | « Nouvelle œuvre », ou « Reprendre l'œuvre en cours » après une coupure |
| Fiche | Série (ou nouvelle série, de zéro ou copiée d'une existante), titre facultatif, techniques (+ ajout), format, date (année, mois, « vers ») |
| Scanner | Pose l'œuvre, touche « Scanner » (ou le bouton « Œuvre » de l'imprimante en mode dossier) |
| Vérifier | Image entière, détail à 100 %, contrôles (coupée, floue, sombre), dimensions en cm |
| Plusieurs scans | Leporellos et grands formats : parties en vignettes, refaire une partie, « c'était la dernière ». Juste après chaque scan, l'appli propose de le refaire s'il ne suit pas la partie précédente, s'il n'a pas assez de zone commune ou si la page n'était pas à plat |

À la validation, l'œuvre reçoit son code interne, attribué une fois pour toutes : technique (lettre),
série (3 lettres, absente sans série), année, numéro — ex. `A-VIV-24-017`. Le site garde ses propres
numéros (`CRH-…`) et fait foi : on peut scanner plus que ce qui sera publié.
L'œuvre détourée part dans les archives (PNG à fond transparent, dpi inscrit ; un JPEG recadré seulement si le détourage est impossible), rangée pour être parcouru
à la main (voir « Rangement des archives »), et trois tailles WebP partent dans `web/` pour l'appli. Rien n'est effacé : les scans refaits ou
annulés vont dans `corbeille/`.

### Métadonnées dans les fichiers

Chaque original et chaque version web porte la fiche de l'œuvre, pour rester identifiable
hors du catalogue :
- EXIF : légende complète (artiste, titre, série, techniques, date, dimensions, code), artiste,
  copyright, date du scan, résolution ;
- XMP / IPTC : titre, créatrice, droits, mots-clés (code, série, techniques) et le bloc IPTC
  « Artwork or Object » (titre, créatrice, date ou date approximative, n° d'inventaire = code,
  description physique, mention de droits).

Le nom de l'artiste se règle par `STATION_ARTISTE`.

### Cadrage, redressement, assemblage

- Détection automatique : couleur du capot mesurée sur le pourtour, poussières ignorées, œuvre
  redressée si elle est penchée (jusqu'à 20°).
- « Ajuster le cadrage » : coins du cadre au doigt ou à la souris, quart de tour, redressement fin,
  retour à l'automatique.
- Œuvres en plusieurs scans : les parties (qui se chevauchent de 3 à 5 cm, de gauche à droite ou de
  haut en bas) sont raccordées automatiquement. Un scan enregistré couché est remis droit. Un raccord douteux est signalé et les
  parties sont alors posées côte à côte. L'image assemblée devient l'original ; les
  fichiers du scanner sont gardés intacts dans `Scans d'origine/`. L'assemblage se fait en pleine
  définition, une page à la fois (moins de 700 Mo de mémoire). Seul le fond noir du scanner et les mains sont enlevés
  (transparence) : le bord du papier est suivi sur chaque scan, et la couverture du carnet qui dépasse reste visible.
- Un leporello est droit : chaque page est redressée d'après ses bords haut et bas (au bout, la feuille se soulève de la
  vitre et l'image y rétrécit), puis calée sur la précédente par le dessin dans toute la zone commune, et par le bord
  du papier là où il n'y a pas de dessin. La couture suit le chemin où les deux pages se ressemblent le plus.

### Trois façons de recevoir le scan (`STATION_SCANNER`)

- `simulation` : pour développer et faire essayer l'interface.
- `escl` : le Pi pilote l'imprimante par le réseau via `sane-airscan` (bouton « Scanner » de l'appli). Option préférée, à valider sur le vrai WF-7840.
- `dossier` : l'imprimante dépose dans le partage Samba `arrivee`, le Pi rattache le fichier à la fiche en attente. Solution de repli sûre.
- Partages réseau sans mot de passe (réseau de la maison seulement), visibles dans le Finder sous « atelier » : `arrivee` (dépôt de l'imprimante) et `Oeuvres` (archives validées, en lecture seule ; les corrections passent par l'appli).

### Robustesse

- SQLite en mode WAL + écritures atomiques (fichier temporaire puis renommage).
- Au redémarrage, un scan interrompu est signalé et l'appli propose de le refaire.
- L'interface affiche « Le poste redémarre, un instant… » tant que le Pi ne répond pas.

## Rangement des archives

```
Oeuvres/
  In comune/
    Recto n°1 - novembre 2023 (A-INC-23-001)/
      Recto n°1 - novembre 2023 (A-INC-23-001).png     œuvre détourée, fond transparent
      Fiche.txt                                          fiche lisible
      Scans d'origine/  Versions web/   .fiche.json      (caché, pour les programmes)
    Sans titre - aquarelle - vers 2023 (A-INC-23-002)/
  Sans série/
```

Le nom commence par ce qu'un humain cherche ; le code entre parenthèses distingue deux œuvres de
même titre et renvoie à l'appli. « Modifier le nom et la fiche », sur la page d'une œuvre enregistrée, change titre, série, date et
technique : le dossier change de série, tous les fichiers sont renommés (scans d'origine compris) et leurs métadonnées
réécrites (PNG, pages, versions web) sans toucher à l'image. Les scans d'origine gardent leur contenu exact, et le code
ne change pas (voir `app/rangement.py`).

## Vers le Drive commun

Toutes les 10 minutes, `envoi-drive.sh` copie les archives vers le Drive commun (rien n'est jamais
effacé côté Drive ; un dossier renommé par une correction y est déplacé de la même façon) ; la mise en ligne sur le site se fait ensuite à la main.

## Relier au site (atelier de cecilerollandhaas.com)

L'atelier du site voit les œuvres enregistrées ici (écran « Sur le Pi »), crée leur fiche d'un clic et
garde séries, techniques et lieux communs avec la station. Code : `app/site.py` (porte `/site/…`).

- Le site joint le Pi par un **Cloudflare Tunnel** déclaré en service privé (**Workers VPC**) : le Pi
  n'a pas d'adresse sur internet, seul le Worker du site peut l'appeler. Le tunnel et le service
  (hôte `localhost`, port 80) se créent dans le compte Cloudflare du site ; sur le Pi :
  `sudo apt install cloudflared` (dépôt de Cloudflare) puis `sudo cloudflared service install <jeton du tunnel>`.
- Chaque appel porte une clé partagée : `STATION_CLE_SITE` dans `/etc/station-scan.env`, même valeur
  que le secret `PI_CLE` du Worker. Sans clé, la porte est fermée.
- Une œuvre **publiée sur le site** est verrouillée ici : sa fiche se modifie dans l'atelier du site et
  revient sur le Pi (dossier, noms de fichiers, Fiche.txt et métadonnées suivent ; le code ne change pas).
- **Sauvegarde du site** : `sauvegarde-site.py` (2 h chaque nuit) copie la base et les fichiers du site
  dans `/srv/sauvegarde-site`, hors des partages, puis `sauvegarde.sh` l'emporte avec le reste.
  Réglages `SITE_URL` et `CLE_SAUVEGARDE` (secret du même nom sur le site) dans `/etc/sauvegarde-atelier.env`.

## Alertes

`battement.sh` envoie un signal de vie à healthchecks.io toutes les 5 minutes (et un échec si
l'appli ne répond pas ou si le disque est plein à 90 %) ; la sauvegarde signale aussi sa réussite.
healthchecks.io prévient Timothée par e-mail.

## Installation sur le Pi

Voir `deploy/` : `install.sh` (paquets, service, Samba, mises à jour auto, sauvegarde nocturne),
`sauvegarde.sh` (restic vers disque USB + Cloudflare R2), `mettre-a-jour.sh` (mise à jour à
distance avec retour arrière automatique). Rien de tout ça n'a encore tourné sur un vrai Pi.
