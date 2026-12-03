# SDK Local Manager

Dépôt : [cdp/sdk-local-manager](https://gitlab.sudokeys.com/cdp/sdk-local-manager) sur le GitLab Sudokeys.

Application de bureau Sudokeys pour gérer les environnements **Odoo locaux** sous Docker : créer un projet, le démarrer, gérer ses bases et ses modules, sans passer par le terminal.

Elle fonctionne sous **macOS**, **Linux** et **Windows 10/11**. Sous Windows, elle installe et maintient son propre environnement Linux (WSL 2) où tournent Docker, les projets et le backend.

---

## Sommaire

- [Fonctionnalités](#fonctionnalités)
- [Architecture](#architecture)
- [Technologies utilisées](#technologies-utilisées)
- [Structure du dépôt](#structure-du-dépôt)
- [Prérequis](#prérequis)
- [Démarrage](#démarrage)
- [Configuration et fichiers locaux](#configuration-et-fichiers-locaux)
- [Organisation d'un projet Odoo](#organisation-dun-projet-odoo)
- [Fonctionnement détaillé](#fonctionnement-détaillé)
- [Tests](#tests)
- [Compilation et publication](#compilation-et-publication)
- [Dépannage](#dépannage)
- [Documentation complémentaire](#documentation-complémentaire)

---

## Fonctionnalités

**Premier lancement**
- Assistant de vérification : dossier des projets, Docker, Git, clé SSH et Traefik.
- Génération d'une clé SSH Ed25519 (régénérable, l'ancienne paire est sauvegardée) et ouverture des pages GitLab ou GitHub pour y déposer la clé publique. La même clé peut servir aux deux services ; la clé privée ne quitte jamais le poste.
- Installation de Traefik (`docker-local-tools`) sans terminal.
- Bandeaux permanents quand les bases des clients sont exposées : disque non chiffré (FileVault, BitLocker, LUKS) ou dossier des projets copié par iCloud.
- Sous Windows : préparation du poste en un clic (WSL, puis environnement Linux « SDK-Manager » avec Docker, Git et le backend), reprise de la clé GitLab Windows, et proposition de copier les projets restés sur `C:\` dans cet environnement.

**Projets**
- Création d'un projet Odoo **standard**, **standard + dépôt d'addons GitLab**, ou **copie d'une instance RIKA** (version Odoo détectée automatiquement).
- Nom de projet mis en forme pendant la saisie (« Client V19 » → `client_v19`), adresse affichée, et refus d'un nom déjà pris à la casse près ; les noms s'affichent en majuscules.
- Connexion facultative à un compte GitLab (jeton personnel en lecture seule, propre à chaque poste) pour rechercher les dépôts et choisir la branche ou le tag au clavier. Un assistant en trois étapes guide la création du jeton ; l'application signale un jeton expiré et prévient une semaine avant son expiration.
- Préparation dans un dossier temporaire puis déplacement en une seule opération : un clone interrompu ne laisse pas de projet à moitié créé.
- Démarrage, arrêt, logs en direct, diagnostic et ouverture d'Odoo dans le navigateur une fois Traefik prêt, en mode normal ou debug (`?debug=1`, `?debug=assets`).
- Suppression réversible : le projet est déplacé dans `.odoo_manager_deleted/`.

**Bases de données**
- Création d'une base vide, restauration d'une sauvegarde ZIP Odoo de toute taille (chargée directement dans PostgreSQL, avec progression), duplication d'une base existante (filestore inclus, copie neutralisée par défaut) et suppression.
- Neutralisation contrôlée des copies : crons métier, serveurs de messagerie et synchronisation bancaire désactivés, puis vérification dans PostgreSQL.
- Capture des e-mails des bases neutralisées dans **Mailpit** (`http://mail.localhost/`), installé en un clic : rien ne part vers l'extérieur, tout reste consultable.
- **IoT Box virtuelle** (Odoo 17.0 à 19.0) à côté des projets, démarrée et reliée à une base depuis le menu **Outils** d'un projet (`http://iot.localhost/`).
- Réinitialisation du mot de passe administrateur et des traductions, régénération des assets.
- Console `psql` ouverte à la demande dans le conteneur, sans exposer de port SQL.
- Suppression automatique des bases 30 jours après leur arrivée sur le poste, filestore compris, pour ne pas garder les données des clients. Bandeau et notification une semaine avant puis la veille ; « Garder 30 jours de plus » repousse l'échéance.

**Modules**
- Recherche, filtres, sélection multiple et barre d'actions groupées.
- Installation, mise à jour ciblée ou complète (`-u all`) et installation d'un « socle » d'applications avec son plan de dépendances.
- Import de modules par ZIP ou depuis un dépôt Git, avec aperçu des versions, contrôles préalables et sauvegarde des versions remplacées.
- Liens symboliques Odoo Enterprise créés et vérifiés automatiquement.
- Gestion des modules absents d'une copie locale, sans désinstaller ni supprimer de données.

**Mises à jour**
- Annonce d'une nouvelle version publiée sur GitLab, lue avec la clé SSH du poste au lancement puis toutes les six heures tant que l'application reste ouverte.
- Bouton **Rechercher une mise à jour** dans « À propos » : vérification immédiate, heure de la dernière vérification, et raison en clair si GitLab n'a pas répondu (réseau, clé SSH refusée). Une version masquée dans la barre latérale y reste installable.
- Mise à jour en un clic dans l'application de bureau : téléchargement avec progression, vérification de la taille et de l'empreinte SHA-512, puis redémarrage sur la nouvelle version (sous macOS, l'application se remplace elle-même ; sous Windows, l'installateur tourne en silencieux ; sous Linux, l'AppImage est remplacée et un paquet `.deb` est confié à l'installateur du système). Le redémarrage attend la fin des actions en cours. Si le téléchargement automatique n'est pas possible, le lien vers la Release reste proposé.

**Actions et suivi**
- Les actions d'un même projet sont mises en file au lieu de s'exécuter en parallèle.
- Une action en cours peut être arrêtée : ses processus sont interrompus puis ses effets défaits (conteneurs démarrés, bases partiellement créées, imports de modules). Les étapes irréversibles refusent l'arrêt.
- Historique des actions, progression en temps réel (SSE) et journal des erreurs consultable dans l'application.
- Actions en cours du projet ouvert sur une ligne compacte (étape, pourcentage, « Suivre ») ; celles des autres projets signalées dans la barre latérale, les actions générales en bas de celle-ci.
- Notifications au-dessus des fenêtres ouvertes, refermables, en pause au survol, regroupées quand elles se répètent, avec « Voir le journal » à la fin d'une action.
- Identifiants RIKA et jeton GitLab mémorisés dans le trousseau du système.

---

## Architecture

```mermaid
flowchart LR
    subgraph Desktop["Application de bureau (Electron)"]
        UI["Interface Next.js / React<br/>(export statique)"]
        Main["Processus principal Electron<br/>main.cjs · preload.cjs"]
    end
    API["Backend Python<br/>odoo_manager_web.py<br/>API HTTP 127.0.0.1:18765"]
    Core["odoo_manager_core<br/>projets · Docker · WSL · Git"]
    Docker["Docker / Docker Compose<br/>Odoo + PostgreSQL"]
    Traefik["Traefik<br/>http://dev.PROJET.localhost"]
    GitLab["GitLab Sudokeys (SSH)<br/>modèle, Odoo, Enterprise"]

    UI -- "fetch /api/*, SSE" --> API
    Main -- "lance et surveille (sidecar)" --> API
    UI -- "IPC isolé (dossiers, trousseau, GitLab, WSL)" --> Main
    API --> Core
    Core --> Docker
    Core --> GitLab
    Docker --- Traefik
```

- Le **backend Python** porte toute la logique métier. Il est embarqué dans l'application sous forme d'exécutable PyInstaller (« sidecar ») et n'écoute que sur `127.0.0.1`.
- L'**interface** est une application Next.js exportée en fichiers statiques, chargée par Electron. Elle n'a pas accès à Node.js : les fonctions natives passent par un `preload` isolé.
- **Sous Windows**, le backend tourne dans la distribution WSL « SDK-Manager », sur un système de fichiers Linux (Odoo y démarre en quelques secondes au lieu d'une minute depuis `C:\`). Si cet environnement ne démarre pas, l'application bascule sur le backend Windows avec Docker Desktop et l'indique. Voir [wsl/README.md](wsl/README.md).
- En développement, Next.js tourne en serveur et redirige `/api/*` vers le backend.

---

## Technologies utilisées

### Interface utilisateur

| Technologie | Version | Utilité |
| --- | --- | --- |
| **Next.js** | 16.3 | Framework React. Sert l'interface en développement et produit l'export statique embarqué dans Electron (`ELECTRON_BUILD=1`). |
| **React** | 19.2 | Construction de l'interface (projets, bases, modules, actions, paramètres). |
| **TypeScript** | 5.9 | Typage du frontend et des échanges avec l'API. |
| **Radix UI Themes** | 3.3 | Composants accessibles (dialogues, onglets, sélecteurs, cases à cocher) utilisés dans `components/ui`. |
| **Tailwind CSS** | 3.4 | Mise en page et styles utilitaires. |
| **PostCSS / Autoprefixer** | 8.4 / 10.4 | Compilation de Tailwind et préfixes CSS navigateurs. |
| **clsx + tailwind-merge** | 2.x | Combinaison des classes CSS sans doublons ni conflits (`lib/utils.ts`). |
| **lucide-react** | 0.468 | Icônes de l'interface. |
| **next-themes** | 0.4 | Thème clair / sombre (sombre par défaut) et mémorisation du choix. |
| **Manrope / JetBrains Mono** | — | Polices embarquées (licence OFL) pour fonctionner hors ligne. |

### Application de bureau

| Technologie | Version | Utilité |
| --- | --- | --- |
| **Electron** | 44.5 | Fenêtre native macOS / Windows / Linux. Lance le backend sur un port libre, surveille son état et expose les API natives via un `preload` isolé. |
| **electron-builder** | 26.15 | Génère les installateurs : `.dmg` (macOS), `.exe` NSIS (Windows), `.deb` et `.AppImage` (Linux). |
| **cross-env** | 10.1 | Variables d'environnement des scripts npm, identiques sur toutes les plateformes. |
| **Node.js** | 22 | Outillage de build et tests Electron (`node --test`). |

### Backend

| Technologie | Version | Utilité |
| --- | --- | --- |
| **Python** | 3.12 | Backend et logique métier, **bibliothèque standard uniquement** (aucune dépendance pip à l'exécution). |
| `http.server` (`ThreadingHTTPServer`) | stdlib | API REST locale et flux temps réel SSE (`/api/stream`). |
| `subprocess`, `threading`, `queue` | stdlib | Exécution des commandes Docker, Git et WSL et file des actions en arrière-plan. |
| `zipfile`, `shutil`, `tempfile` | stdlib | Imports ZIP contrôlés, sauvegardes et restaurations, préparation atomique des projets. |
| `urllib`, `http.cookiejar` | stdlib | Téléchargement des copies RIKA et appels HTTP vers Odoo (création et duplication de base). |
| **PyInstaller** | — | Transforme le backend en exécutable autonome embarqué dans l'application (aucun Python requis chez l'utilisateur). |
| **unittest** | stdlib | Tests du backend. |

### Outils pilotés par le gestionnaire

| Outil | Utilité |
| --- | --- |
| **Docker / Docker Compose** | Exécution des conteneurs Odoo et PostgreSQL de chaque projet. |
| **Docker Desktop** | Moteur Docker sous macOS, et sous Windows en mode de repli ; le gestionnaire peut le lancer. |
| **WSL 2** (Windows) | Distribution « SDK-Manager » (Debian 12, Docker Engine, Git) installée et mise à jour par l'application. |
| **Traefik** | Reverse proxy local : chaque projet est accessible via `http://dev.PROJET.localhost/`. |
| **PostgreSQL** | Base de données des instances Odoo (dans les conteneurs, aucun port exposé). |
| **Odoo Community / Enterprise** | Code source récupéré depuis GitLab pour chaque projet. |
| **Git + SSH** | Clonage du modèle Docker, d'Odoo, d'Enterprise et des dépôts d'addons (`gitlab.sudokeys.com:10022`). |
| **RIKA** | Source des copies d'instances clientes à importer. |

### Intégration continue

| Technologie | Utilité |
| --- | --- |
| **GitHub Actions** | Compile nativement macOS (`macos-15`), Linux (`ubuntu-22.04`) et Windows, construit l'image WSL, lance les tests et des tests de démarrage de l'application installée (`.github/workflows/build-desktop.yml`). |
| **GitLab CI** | Même chaîne sur les runners du GitLab Sudokeys (`.gitlab-ci.yml`), à lancer à la main depuis *Build › Pipelines* : un tag ne déclenche rien. La compilation de référence reste celle de GitHub Actions ; GitLab héberge les installateurs (voir *Publier les installateurs sur GitLab*). |
| **Scripts shell / Python** (`scripts/`) | Build local, numérotation des versions, tag de build, image WSL, tests de fumée et autorisation des builds macOS privés. |

---

## Structure du dépôt

```text
SDK-Local-Manager/
├── odoo_manager_web.py          # Backend : API HTTP, actions, projets, bases, modules
├── odoo_manager_runtime.py      # Initialisation des flux et journaux du backend empaqueté
├── odoo_manager_core/           # Logique métier réutilisable
│   ├── config.py                #   Paramètres persistants (ManagerSettings, SettingsStore)
│   ├── platform.py              #   Détection OS, chemins et commandes WSL, terminaux
│   ├── project_creator.py       #   Création de projets (Git, Enterprise, RIKA, liens)
│   ├── project_service.py       #   Docker Compose, commandes Odoo, processus actifs
│   ├── jobs.py                  #   Arrêt des actions et retour arrière
│   ├── migration.py             #   Copie des projets de C:\ vers l'environnement WSL
│   ├── docker_api.py            #   État de Docker lu par l'API du moteur
│   ├── system.py                #   État de Docker et choix du moteur (natif ou WSL)
│   ├── traefik.py               #   Détection des instances Traefik et de leurs ports
│   ├── git_checkouts.py         #   Dépôt, branche et adresse d'origine des modules
│   ├── windows_links.py         #   Liens d'addons sous Windows
│   └── version.py               #   Version publiée par /api/version
├── odoo-manager-next/           # Frontend et application de bureau
│   ├── app/                     #   Page Next.js (page.tsx : état et assemblage), styles globaux, icônes
│   ├── components/              #   Composants par domaine : databases/, modules/, projects/, jobs/,
│   │                            #   notices/, settings/, onboarding/, shell/, common/ ; primitives dans ui/
│   ├── hooks/                   #   Hooks React (filtres de modules, notifications, en-tête collant…)
│   ├── lib/                     #   Client API, types, pont desktop et utilitaires, avec leurs tests
│   ├── assets/app-icon.png      #   Source 1024 px de l'icône de l'application
│   ├── electron/                #   main.cjs, preload.cjs, runtime.cjs, wsl.cjs, gitlab.cjs, icônes, tests
│   ├── public/                  #   Polices et icônes des applications Odoo
│   └── electron-builder.yml     #   Configuration des installateurs
├── wsl/                         # Image de la distribution WSL « SDK-Manager »
├── scripts/                     # Build, versionnage, image WSL, tests de fumée
├── tests/                       # Tests unitaires Python
├── docs/                        # API locale et application Electron
├── archive/cli/                 # Ancien menu en ligne de commande, plus utilisé par l'application
├── odoo_next_gui.sh             # Lanceur de développement (API + Next.js)
├── .github/workflows/           # Compilation multiplateforme (GitHub Actions)
└── .gitlab-ci.yml               # Compilation multiplateforme (GitLab CI)
```

---

## Prérequis

**Pour utiliser l'application**
- macOS : Docker Desktop.
- Linux : Docker Engine avec Compose.
- Windows : rien à installer au préalable. L'application active WSL (avec l'autorisation de l'utilisateur) et installe son environnement Linux ; Docker Desktop ne sert qu'en mode de repli.
- Une clé SSH enregistrée sur GitLab Sudokeys. L'assistant de premier lancement peut la générer.

**Pour développer**
- Python 3.12
- Node.js 22 et npm
- PyInstaller pour construire le backend embarqué : `python -m pip install pyinstaller`
- Docker, pour construire l'image WSL

---

## Démarrage

### Application installée

Installer le paquet correspondant au système (`.dmg`, `.exe`, `.deb` ou `.AppImage`) puis lancer **SDK Local Manager**.

### Désinstaller

**Paramètres › Avancé › Désinstaller**, sur les trois systèmes. Le backend arrête et retire les conteneurs des projets, Traefik (s'il a été installé par le gestionnaire), Mailpit et l'IoT Box, puis efface la corbeille et les dossiers `.odoo_manager_*` du dossier des projets ; les données écrites par PostgreSQL, qui appartiennent à root sous Linux, passent par un conteneur. L'application efface ensuite sa configuration, ses journaux et les accès enregistrés, puis se retire : corbeille sous macOS, désinstallateur sous Windows, fichier `.AppImage` supprimé, ou `apt-get remove` avec le mot de passe administrateur pour le paquet `.deb` (la commande est donnée si la demande est refusée).

La case **Supprimer aussi mes projets et leurs bases** efface en plus chaque projet ; sous Windows, elle désinscrit l'environnement Linux « SDK-Manager », qui contient les projets. Décochée, les projets restent sur le disque (et l'environnement Linux sous Windows). Les images Docker, `~/docker-local-tools` et Docker lui-même ne sont pas retirés : d'autres outils du poste peuvent s'en servir.

### Environnement de développement

Cloner le dépôt :

```bash
git clone ssh://git@gitlab.sudokeys.com:10022/cdp/sdk-local-manager.git && cd sdk-local-manager
```

Installer les dépendances du frontend :

```bash
cd odoo-manager-next && npm ci
```

Lancer l'API Python et Next.js ensemble ; le script ouvre l'interface sur `http://127.0.0.1:3000/` :

```bash
./odoo_next_gui.sh
```

Variantes : `./odoo_next_gui.sh --background` (via tmux si disponible) et `./odoo_next_gui.sh --stop`.

Le script protège l'API par un jeton, conservé dans `.odoo_manager_dev_token` (non suivi par Git) : sans lui, n'importe quel programme du poste, y compris un module Odoo dans un conteneur, pourrait piloter le gestionnaire. Il ouvre l'interface avec le jeton à la fin de l'adresse (`#sdk_token=…`, jamais envoyé au serveur) ; la page le garde pour cette adresse et l'envoie elle-même. Next.js ne l'ajoute pas aux requêtes qu'il relaie : tout ce qui joint le port 3000, un conteneur par `host.docker.internal` par exemple, l'obtiendrait. Une page ouverte sans ce lien est refusée : rouvrir l'adresse affichée par le script. Pour une autre adresse (route Traefik), le lien d'ouverture est dans Paramètres › Avancé. Le backend refuse de démarrer sans `ODOO_MANAGER_API_TOKEN`.

Lancer seulement le backend :

```bash
ODOO_MANAGER_API_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
ODOO_MANAGER_API_TOKEN="$ODOO_MANAGER_API_TOKEN" python3 odoo_manager_web.py
```

Transmettre ce même jeton dans l'en-tête `X-SDK-Manager-Token` des requêtes. Par défaut, le backend écoute sur `127.0.0.1` ; modifier explicitement `ODOO_GUI_HOST` peut l'exposer sur d'autres interfaces et ne doit être fait qu'en connaissance du risque.

Lancer seulement le frontend, en pointant vers une API déjà démarrée :

```bash
cd odoo-manager-next && ODOO_MANAGER_API=http://127.0.0.1:18765 npm run dev -- --hostname 127.0.0.1 --port 3000
```

---

## Configuration et fichiers locaux

Les paramètres se modifient dans **Paramètres** : dossier des projets, commande Docker, dossier Traefik, port de l'API, fréquence de vérification, etc.

| Élément | macOS | Windows | Linux |
| --- | --- | --- | --- |
| Configuration (`config.json`) | `~/Library/Application Support/Odoo Manager/` | `%APPDATA%\Odoo Manager\` | `~/.config/odoo-manager/` |
| Journaux du backend | `~/Library/Logs/Odoo Manager/` | `%LOCALAPPDATA%\Odoo Manager\logs\` | `~/.local/state/odoo-manager/` |
| Environnement Linux | — | `%LOCALAPPDATA%\SDK Local Manager\wsl` | — |

Les identifiants RIKA et le jeton GitLab sont chiffrés par le trousseau du système (Electron `safeStorage`), jamais écrits en clair dans `config.json`.

Variables d'environnement utiles :

| Variable | Rôle |
| --- | --- |
| `ODOO_MANAGER_CONFIG` / `ODOO_MANAGER_CONFIG_DIR` | Fichier ou dossier de configuration à utiliser. |
| `ODOO_MANAGER_LOG_DIR` | Dossier des journaux du backend. |
| `ODOO_GUI_HOST` / `ODOO_GUI_PORT` | Adresse et port d'écoute de l'API. |
| `ODOO_MANAGER_API_TOKEN` | Jeton obligatoire pour le backend ; à garder secret et à transmettre aux clients autorisés. Les lanceurs le définissent automatiquement. |
| `ODOO_MANAGER_API` | URL de l'API utilisée par Next.js en développement. |
| `ODOO_WORKSPACE` | Dossier des projets proposé par défaut, tant qu'aucun n'est enregistré dans les paramètres. |

Ports utilisés :

| Port | Usage |
| --- | --- |
| `18765` | API locale du gestionnaire (`127.0.0.1` uniquement). Un port libre est choisi s'il est occupé. Voir [docs/api-locale.md](docs/api-locale.md). |
| `80` / `443` | Accès aux projets via Traefik. Si un autre service (Apache, IIS, un autre Traefik…) occupe déjà un de ces ports au démarrage de Traefik, un port libre le remplace (`8080`, puis `8081`… pour `80`) : les adresses deviennent `http://dev.PROJET.localhost:8080/`. Le compose de `docker-local-tools` n'est pas modifié : Traefik démarre depuis une copie où seuls les ports changent (`.odoo_manager_runtime/traefik.compose.yml` du dossier des projets), quelle que soit la version de Docker. Le port de remplacement est repris aux démarrages suivants tant que le port d'origine reste pris. |
| `8069` / `5432` | Odoo et PostgreSQL, internes aux conteneurs. |
| `10022` | SSH sortant vers GitLab Sudokeys. |
| `3000` | Next.js, en développement uniquement. |

---

## Organisation d'un projet Odoo

```text
Odoo-projects/
└── PROJET/
    ├── docker-compose.yml       # Modèle docker-odoo-local configuré pour le projet
    ├── odoo.conf
    └── odoo/
        ├── odoo/                # Odoo Community
        ├── addons-store/        # Sources réelles des modules
        │   ├── odoo_entreprise/ #   Odoo Enterprise
        │   └── <dépôt ou module importé>
        └── addons/              # Liens symboliques relatifs lus par Odoo
```

Les modules sont toujours **copiés dans `addons-store/`** et **exposés par un lien relatif dans `addons/`**. Un projet reste ainsi autonome et déplaçable, et le gestionnaire sait quelles entrées il peut remplacer ou supprimer sans risque.

Les formulaires sont pré-remplis avec les valeurs par défaut d'Odoo : master password `odoo`, compte `admin` / `admin`. Elles peuvent être modifiées à la création d'une base.

---

## Fonctionnement détaillé

### Créer un projet

Le nom saisi est mis en forme pendant la frappe, et de nouveau par le backend : minuscules, accents retirés, un `_` à la place des espaces et autres caractères refusés, ni séparateur au début ni à la fin (`lib/project-name.ts`, `normalize_project_name`). Il devient l'adresse `dev.<nom>.localhost`, le dossier et les conteneurs. Traefik ignorant la casse, un nom déjà pris en majuscules (`AKAAZ` pour `akaaz`) est refusé. L'interface affiche les noms en majuscules ; la confirmation de suppression ignore la casse.

Le backend récupère le modèle Docker, Odoo Community et Odoo Enterprise depuis GitLab, configure le projet puis crée les liens relatifs des modules. Git est appelé avec des arguments structurés, sans terminal interactif ni demande d'identifiants. Quand un autre projet contient déjà le même dépôt, ses objets servent de cache local puis sont dissociés : chaque projet reste autonome.

**Copie depuis RIKA** demande le nom de l'instance et les identifiants Sudokeys, génère et télécharge la copie, contrôle le ZIP, puis détecte la version Odoo avant de préparer le modèle Docker correspondant.

### Restaurer une sauvegarde

Dans l'onglet **Bases**, **Restaurer une sauvegarde ZIP** remplace le passage par `/web/database/selector`. Le fichier est écrit progressivement sur disque, puis `dump.sql` est lu dans le ZIP et envoyé **directement à `psql`** dans le conteneur PostgreSQL (`docker exec -i`), sans passer par Odoo ni rien décompresser sur le disque ; le filestore suit en flux tar vers le conteneur Odoo. Le fichier temporaire est supprimé à la fin, y compris en cas d'erreur.

La restauration par Odoo (`/web/database/restore`) échouait sur les grosses bases : Odoo recopie l'archive dans le `/tmp` du conteneur et y décompresse le dump (31 Go pour un ZIP de 4 Go), se relance lui-même au-delà de `limit_time_real` (20 min dans le modèle) au milieu de l'opération, charge le code de tous les modules (un paquet Python manquant fait tout échouer à la fin) et laisse ses fichiers temporaires derrière lui. Désormais :

- l'espace libre est contrôlé avant de commencer (environ 70 % du dump pour la base, plus 2 Go) ;
- la base est créée comme Odoo la crée (encodage unicode, tri « C »), avec les extensions que le dump demande, créées par le superutilisateur dans le schéma que le dump leur donne (`unaccent_schema` des sauvegardes Odoo.sh, pgvector compris : l'image PostgreSQL passe au besoin sur `pgvector/pgvector`) ;
- la session `psql` reçoit plus de mémoire pour les index et plusieurs processus par index (`PGOPTIONS`), d'après les ressources de Docker ;
- chaque table est chargée déjà figée (`COPY … WITH (FREEZE)` après un `TRUNCATE` de la table vide, dans la même transaction) : sans cela, PostgreSQL réécrit toutes les pages à leur première lecture, pendant la construction du premier index. Sur une sauvegarde Odoo.sh de 2,7 Go, la restauration passe en moyenne de 5 min 20 à 3 min 50 sur un Mac (données dans le dossier du projet), et de 3 min à 1 min 45 sur un disque rapide ;
- clés, index et contraintes (le post-data, la plus longue étape) sont mis de côté pendant le chargement puis construits table par table, avec une progression mesurée. Sous Linux et WSL, trois sessions PostgreSQL les construisent en même temps (les clés étrangères sont créées `NOT VALID` puis contrôlées en parallèle, ce qui donne le même résultat) : environ 30 % de moins sur cette étape. Sous macOS, les données de PostgreSQL passent par le partage de fichiers de Docker Desktop, déjà saturé par une seule session : l'ordre du dump est gardé ;
- les erreurs de `psql` sont comptées et affichées (Odoo les ignorait sans rien dire) ; un chargement interrompu supprime la base partielle ;
- les paquets Python déclarés par les modules installés (`external_dependencies`) sont installés dans le conteneur et ajoutés à `init/requirements_pip.txt` ;
- le master password n'est plus demandé.

La base est déclarée comme une copie (nouvel identifiant, comme le fait Odoo) et la **neutralisation** est activée par défaut. Crons métier, serveurs de messagerie et synchronisation bancaire sont désactivés en SQL avant qu'Odoo n'ouvre la base, puis le gestionnaire lance le moteur de neutralisation des modules installés et vérifie dans PostgreSQL que la base est marquée neutralisée, que les crons métier sont inactifs (seul l'autovacuum peut rester actif), qu'aucun serveur de messagerie exploitable n'est actif et qu'aucune synchronisation bancaire ne peut joindre la banque. Le seul serveur sortant conservé est le SMTP factice de la neutralisation, redirigé vers `mailpit:1025` : quand Mailpit tourne sur le réseau `traefik-local`, les e-mails y sont capturés ; sinon, leur envoi échoue comme avant. Odoo 16 à 20 utilisent le moteur natif ; Odoo 12 à 15 appliquent un repli limité aux crons, aux serveurs de messagerie et à la synchronisation bancaire. La synchronisation bancaire est coupée par le gestionnaire à toutes les versions, comme le fait Odoo 16 et suivants : lien Odoo Fin marqué `duplicate`, jetons et mots de passe des fournisseurs effacés (Ponto et Yodlee d'Odoo 12, modules OCA `account_statement_import_online*`), fournisseurs OCA archivés. Sans cela, une copie qui renouvelle un jeton de la banque peut bloquer la synchronisation de la production. Le bouton **Neutraliser et contrôler** rejoue cette passe sur une base existante.

Une base neutralisée l'est de nouveau après chaque installation ou mise à jour de module, avant le redémarrage d'Odoo : un addon nouvellement chargé ne peut pas réactiver un cron ou une intégration externe.

### Restes d'une restauration interrompue

Une restauration faite par Odoo et coupée en route (version précédente du gestionnaire, gestionnaire de bases d'Odoo) laisse dans le `/tmp` du conteneur Odoo la copie du ZIP et le dump décompressé, soit plusieurs dizaines de Go. Ils sont supprimés au démarrage du projet s'ils ont plus de 10 minutes, qu'aucun processus ne les utilise et qu'aucun `psql` ne tourne. La base laissée à moitié chargée (aucune clé étrangère) est signalée par le diagnostic du projet : il faut la supprimer puis restaurer de nouveau la sauvegarde.

### Démarrage et paquets Python manquants

Quand Odoo répond en erreur 500 pendant son chargement, le journal du lancement en cours est lu : un paquet Python manquant (`No module named 'openai'`) est installé dans le conteneur, noté dans `init/requirements_pip.txt`, puis le serveur est relancé. Une base qui échoue trois fois à se charger pour une autre raison arrête l'attente avec l'erreur d'Odoo, au lieu d'attendre dix minutes.

Le serveur Odoo est lancé dans son conteneur par le gestionnaire, pas par le conteneur lui-même : un conteneur redémarré ailleurs (Docker Desktop relancé, `docker compose start`) revient sans Odoo, et Traefik répond `502 Bad Gateway`. L'aperçu des projets vérifie donc aussi le serveur (au plus toutes les 15 s, et à chaque événement Docker) : le projet est alors signalé « Odoo arrêté », en orange, et **Démarrer** reste proposé. **Ouvrir Odoo** relit cet état juste avant d'ouvrir le navigateur et, si le serveur manque, lance d'abord le démarrage puis attend qu'Odoo réponde.

Traefik 3.6 peut cesser de suivre les démarrages de conteneurs sans rien journaliser : la route de tout projet démarré ensuite répond `404 page not found`, configuration correcte ou non. Quand la route d'un projet reste en 404 sans cause trouvée (labels, réseau, port, middlewares), le gestionnaire redémarre Traefik une fois, ce qui lui fait relire tous les conteneurs.

Le websocket d'Odoo (messages en direct, vues ouvertes par l'IA, notifications) passe par la route Traefik `/websocket` du modèle de projet, qui vise le port gevent `8072`. Odoo n'ouvre ce port qu'avec des `workers` : sans eux, réglage des projets locaux, il sert le websocket sur son port HTTP `8069`, et la route répondait `502`. Au démarrage d'un projet, le gestionnaire fait viser à cette route le port qui correspond à `odoo.conf` (`8069` sans workers, port gevent avec). Il garde une copie du compose (`docker-compose.yml.websocket.bak.*`) et recrée une fois le conteneur Odoo, qui garde les étiquettes de sa création.

### Supprimer une base

La base est supprimée directement dans PostgreSQL (connexions coupées, `DROP DATABASE`), puis son filestore, par le conteneur Odoo ou sur le disque si le projet est arrêté. Le gestionnaire de bases d'Odoo n'intervient plus : il exigeait Odoo joignable via Traefik et capable d'ouvrir la base, si bien qu'une base cassée ou un Traefik qui ne voit plus le projet empêchaient la suppression. Le master password n'est plus demandé.

### Données d'un module déjà présentes dans la base

Une mise à jour (`-u`) échoue quand une nouvelle version d'un module apporte des données qu'un utilisateur a déjà créées à la main, sans identifiant XML : Odoo tente de les créer une seconde fois (`duplicate key value violates unique constraint "res_country_state_name_code_uniq"`, cantons suisses ajoutés à `base` en 16.0). Le gestionnaire lit alors dans le journal le fichier en cours de chargement (`loading base/data/res.country.state.csv`) et la clé en double, relit ce fichier (CSV ou XML) dans le conteneur, rapproche chacune de ses lignes de l'enregistrement existant de même clé et lui attribue l'identifiant XML manquant, comme le fait la migration d'Odoo, puis relance la mise à jour (`odoo_manager_core/data_conflicts.py`, huit fichiers au plus par action). Les enregistrements déjà rattachés au module ne sont pas touchés.

Les scripts de neutralisation d'Odoo 15 à 20 n'insèrent que des paramètres système (`ON CONFLICT`) et un serveur de messagerie factice : ils ne provoquent pas ces collisions.

### Performances

**Paramètres › Performances** compare la mémoire et les processeurs de l'ordinateur à ceux dont dispose Docker et propose une répartition : le système garde au moins 4 Go (35 % au-delà), Docker reçoit le reste (8 Go → 4 Go, 16 Go → 10 Go, 32 Go → 20 Go), tous les processeurs jusqu'à 4 puis tous sauf deux, et 2 à 4 Go de swap.

- **macOS** : un bouton applique la recommandation. Docker Desktop est arrêté (`docker desktop stop`), ses réglages sont écrits dans `~/Library/Group Containers/group.com.docker/settings-store.json` (copie de l'original en `.odoo-manager.bak`), puis il redémarre. Les projets démarrés s'arrêtent avec lui.
- **Windows** : la mémoire de Docker est celle de WSL. Le bouton écrit la recommandation dans la section `[wsl2]` de `%UserProfile%\.wslconfig` (autres réglages conservés, valeur déjà plus grande gardée, copie de l'original en `.sdk-manager.bak`), arrête le backend, redémarre WSL (`wsl --shutdown`, qui arrête aussi les autres distributions) puis relance l'application. L'application lit elle-même la mémoire et les processeurs de Windows et les transmet au backend, qui ne voit que la machine virtuelle.
- **Linux** : Docker utilise directement toute la machine, rien à régler.

Chaque PostgreSQL de projet est réglé à son démarrage d'après les ressources de Docker (`ALTER SYSTEM`, dans `postgresql.auto.conf` : les réglages survivent à la recréation du conteneur) : cache partagé (1/8 de la mémoire), mémoire des index et des requêtes, journal de 2 Go entre deux points de contrôle, `synchronous_commit = off` (base locale : un arrêt brutal perd au plus la dernière seconde, sans corrompre la base), coûts adaptés aux SSD et requêtes parallèles. Le cache ne change qu'au redémarrage de PostgreSQL, fait seulement quand le serveur Odoo est arrêté. Désactiver **Optimiser PostgreSQL** retire les réglages posés par le gestionnaire.

### Durée de conservation des bases

Une base qui arrive sur le poste est supprimée 30 jours plus tard, avec son filestore : base restaurée depuis une sauvegarde, base dupliquée (la copie garde l'échéance de l'original), ou base trouvée dans PostgreSQL sans que le gestionnaire l'ait créée (restaurée par le gestionnaire de bases d'Odoo, ou présente avant cette règle : ses 30 jours partent de sa découverte). Seule une base vide créée par le gestionnaire est conservée. La règle ne se désactive pas ; **Garder 30 jours de plus**, dans le bandeau ou le menu « ⋯ » d'une base, repousse l'échéance autant de fois que nécessaire.

Le registre (`database_retention.json`, dans le dossier de configuration) reconnaît une base par son nom et son identifiant PostgreSQL : une base supprimée puis recréée sous le même nom repart pour 30 jours. Le gestionnaire relève les bases des projets démarrés toutes les heures. Un projet arrêté est relevé à sa première rencontre puis tous les 30 jours, et à chaque échéance : ses conteneurs démarrent sans lancer Odoo, le temps du relevé et des suppressions, puis s'arrêtent. Ces passages sont des actions de l'historique, qui attendent la fin des actions en cours sur le projet. Les projets de la corbeille sont supprimés définitivement 30 jours après leur suppression.

### Modules absents d'une copie locale

Avant une mise à jour complète, le gestionnaire détecte les modules en état `to install`, `to upgrade` ou `to remove`, que leur code soit disponible ou non. Les modules inutiles pour la recette locale peuvent être exclus : seule leur opération en attente est annulée, sans désinstallation ni perte de données. L'exclusion est refusée si un module actif dont le code est présent en dépend.

Tant qu'une exclusion existe, la mise à jour complète utilise la liste explicite des modules installés dont le code est disponible au lieu de `-u all`. Les exclusions apparaissent dans le diagnostic et se réactivent depuis la même fenêtre.

### Ajouter des modules depuis un dépôt Git

Dans **Modules**, renseigner l'URL du dépôt et une branche ou un tag compatible avec la version Odoo, puis choisir les modules dans la liste lue en direct.

- **Ajouter** refuse un module déjà présent, avant toute modification.
- **Mettre à jour** remplace uniquement les copies gérées dans `addons-store/` et leur lien dans `addons/` ; les autres dossiers sont protégés.
- **Remplacer** concerne un module fourni par un autre dépôt du projet. C'est le cas d'un projet créé depuis le dépôt de production du client (« Dépôt d'addons GitLab »), qui embarque ses dépôts d'addons. Pour tester une autre branche, l'import copie le module dans `addons-store/` et y fait pointer `addons/`. L'autre dépôt n'est pas modifié et son lien est noté : **Revenir à la version du dépôt**, dans le menu du module, le rétablit. Les modules d'Odoo et d'Enterprise restent bloqués.
- Le dépôt est récupéré dans un dossier temporaire (cinq minutes au plus). Les liens symboliques et les noms de modules ambigus sont refusés. Les dépôts privés utilisent les accès Git déjà configurés, sans jeton dans l'URL.
- Les versions remplacées sont conservées dans `.odoo_manager_backups/modules/<projet>` ; un import qui échoue ou qu'on arrête est défait.
- L'opération ne prépare que le **code** : installer ou mettre à jour ensuite les modules dans la base.
- Le dépôt, la branche et le commit importés sont notés dans `addons-store/.odoo_manager_imports/sources.json`, pour la vue **Par dépôt**. Un import ZIP ou une suppression du module efface cette note.

### Modules par dépôt

Dans **Modules**, la vue **Par dépôt** regroupe les modules selon le dépôt d'où vient leur code, avec la branche chargée (ou l'étiquette, sinon le commit) et l'adresse du dépôt. Les recherches et les filtres s'appliquent comme dans la liste. La case d'un dépôt sélectionne tous ses modules, pour les mettre à jour d'un coup. Le choix de la vue est mémorisé sur le poste.

Le dépôt d'un module est lu sans lancer Git (`odoo_manager_core/git_checkouts.py`) :

- **Clone Git** : branche, étiquette et adresse `origin` lues dans `.git` (worktrees compris).
- **Archive SDK** : dépôt téléchargé depuis la plateforme SDK, sans `.git` ; son fichier `info.sdk` donne l'adresse, la branche active et le commit.
- **Copie importée** : module ajouté par **Ajouter des modules › Depuis un dépôt Git** (voir plus haut).
- **Copie rangée à la racine d'`addons-store`** : elle est classée sous le dépôt du projet qui contient un module du même nom. Mettre ce dépôt à jour ne change pas la copie.
- Le code d'Odoo et d'Odoo Enterprise ferme la liste, replié.

Les dossiers du projet et `odoo/` ne comptent jamais comme dépôt d'un module : ils peuvent être le dépôt du modèle de projet ou le dépôt de production du client, qui ne suivent pas les copies d'`addons-store`.

Un clic sur la branche d'un dépôt d'`addons-store` (clone, archive SDK ou copie importée) en change. Le code d'un projet est le même pour toutes ses bases : un seul serveur Odoo, un seul chemin des modules. La nouvelle branche vaut donc pour toutes les bases du projet. Avant de confirmer, le gestionnaire liste les bases qui utilisent des modules de ce dépôt et propose de les mettre à jour juste après, une par une (case cochée par défaut ; projet démarré si besoin, modules exclus localement d'une base laissés de côté). Sans cette mise à jour, une base garde les écrans et les données de l'ancienne branche alors que son code a changé. Pour faire tourner deux branches en même temps, chacune sur sa base, il faut deux projets.


### Ouvrir Odoo sur mobile

Le bouton téléphone de chaque base, ou **Outils > Sur mobile (QR code)** pour un projet, ouvre une fenêtre avec un QR code : il suffit de le scanner avec le téléphone, connecté au même Wi-Fi, pour arriver directement sur la base. L'accès s'ouvre tout seul et reste ouvert jusqu'à **Couper l'accès**, ou jusqu'à l'arrêt de Docker. Un seul projet à la fois. Il passe par le port 8069 de ce poste, sur son adresse Wi-Fi uniquement.

Les échanges ne sont pas chiffrés : mots de passe et données restent lisibles sur le réseau, à n'ouvrir que sur un Wi-Fi de confiance. Si le téléphone n'arrive pas à se connecter, vérifie le pare-feu du poste.

### Mode hors ligne

Traefik répond toujours, même quand Odoo est coupé (« Bad Gateway ») : une page ouverte sur `dev.<projet>.localhost` ne perd donc jamais vraiment le réseau. Pour tester le mode hors ligne d'Odoo, le menu **Outils** d'un projet démarré propose **Préparer une adresse de test** : Odoo s'ouvre aussi sur `http://localhost:8070/`, réservée à ce poste (il faut s'y reconnecter une fois). **Passer hors ligne** coupe cette adresse, et l'accès mobile du projet s'il est ouvert : les pages ouvertes dessus perdent vraiment le réseau (connexion refusée), alors qu'Odoo et ses bases restent démarrés. **Repasser en ligne** rétablit l'accès, **Fermer l'adresse de test** la retire. Les données ne sont pas touchées.

Une page ne voit la coupure qu'à sa prochaine demande au serveur : rien ne change à l'écran tant qu'on ne clique pas sur un menu ou une fiche, puis le bandeau « Travail hors ligne » apparaît. Seuls les écrans ouverts avant la coupure restent consultables : parcours-les d'abord en ligne. Le mode hors ligne de tout Odoo n'existe qu'à partir de la 20.0 : avant, seule la caisse en a un, les autres écrans affichent « Connexion perdue ».

### IoT Box virtuelle

Le menu **Outils** d'un projet démarré (Odoo 17.0, 18.0 ou 19.0) lance une IoT Box dans le conteneur `iotbox`, page sur `http://iot.localhost/`. Il n'y a qu'une box sur la machine, comme une vraie box reliée à une base à la fois : elle tourne avec le code Odoo du projet choisi, donc dans sa version, et passer sur un autre projet la recrée. Sa configuration (base reliée, numéro de série) reste dans le volume `odoo-manager-iotbox-<version>`.

- **Relier l'IoT Box à <base>** fait ce que fait l'assistant « Connecter une IoT Box » d'Odoo : application IoT installée si besoin (module `iot`, Enterprise), jeton d'appairage écrit dans la base, puis envoyé à la box. La box joint Odoo par le réseau Docker (`odoo-<projet>:8069`) ; l'action attend qu'elle apparaisse dans l'application IoT.
- Le code du projet est monté **en lecture seule**. Les pilotes que la box télécharge depuis la base vont dans un espace en mémoire, rempli au démarrage avec ceux du projet.
- **Appareils du réseau** : Docker Desktop ne laisse passer ni multicast ni diffusion, donc la recherche habituelle d'une box (mDNS, SNMP en diffusion) ne voit rien depuis le conteneur. Une connexion directe passe : chaque minute, la box cherche les nouvelles adresses du réseau local du poste (`/24`, ports 631, 515 puis 9100 : une imprimante trouvée n'est plus jamais sollicitée, car une Zebra n'accepte qu'une connexion à la fois sur 9100 et se bloque si on l'y dérange) et donne les adresses trouvées à CUPS, qui identifie chaque imprimante par SNMP. Elles remontent ensuite dans l'application IoT comme avec une vraie box, en général en une à deux minutes (jusqu'à 4 minutes en 17.0 et 18.0). Le réseau à balayer est celui du poste à la création de la box : démarrer ou relier la box sur un autre réseau la recrée.
- L'image (`odoo_manager_core/iot_box.py`) part de `sudokeys/docker-odoo-local:<version>`. Le code IoT est écrit pour le Raspberry Pi, et hors Pi le code 19.0 passe en mode « Test », qui ne charge **aucun** pilote : la box se présente donc comme un Pi (`platform.release`). Le serveur de la box tourne sous l'utilisateur `pi`, pas en root. L'image fournit cet utilisateur, un `sudo`, un `git`, un `nmcli`, un `systemctl` et un `wlr-randr` inertes (la box ne se met jamais à jour), les fichiers que le Pi expose (numéro de série, modèle), CUPS et dbus. Odoo 17/18 ne choisit la base d'une requête que par la session : la box en ouvre une sur la base reliée. La box 19.0 envoie la base dans l'en-tête `X-Odoo-Database`.
- **Tickets sur une imprimante ZPL (Zebra)** : Odoo envoie toujours un ticket de caisse en image ESC/POS, qu'une Zebra ne sait pas lire : CUPS annonce un envoi réussi et rien ne sort, y compris avec une vraie box. Dans la box, l'envoi réseau de CUPS traduit ces images en ZPL pour les imprimantes dont le nom contient « ZPL » ; le ZPL natif passe tel quel. La largeur et la hauteur valent pour l'envoi et ne sont pas enregistrées dans l'imprimante.
- Limites : pas d'appareils USB (Docker Desktop ne les transmet pas) ; pas d'écran client ; pas de terminal Worldline ni Six (bibliothèques 32 bits du Raspberry Pi). Une imprimante sans SNMP activé n'est pas identifiée. Les terminaux Ingenico joignent la box sur le port 9000 du poste, publié s'il est libre ; le pare-feu du poste doit l'accepter. Reliée, la box demande comme une vraie un certificat HTTPS à odoo.com avec l'identifiant de la base.
---

## Tests

Backend Python :

```bash
python3 -m unittest discover -s tests -v
```

Frontend (types et utilitaires) et processus Electron :

```bash
cd odoo-manager-next && npm run typecheck && npm run test:lib && npm run test:desktop
```

### Qualité du code

| Outil | Rôle | Configuration |
| --- | --- | --- |
| **ESLint** | Règles Next.js, React et TypeScript du frontend et d'Electron | `odoo-manager-next/eslint.config.mjs` |
| **Prettier** | Mise en forme du frontend | `odoo-manager-next/.prettierrc.json` |
| **ruff** | Lint et mise en forme du backend Python | `pyproject.toml` |

Vérifier avant de commiter :

```bash
cd odoo-manager-next && npm run lint && npm run format:check && cd .. && ruff check . && ruff format --check .
```

Corriger la mise en forme :

```bash
cd odoo-manager-next && npm run format && cd .. && ruff check --fix . && ruff format .
```

ruff s'installe avec `pipx install ruff==0.17.6`, la version de la CI (`.github/workflows/validate.yml`) : une autre version peut formater autrement. Dans VS Code, les extensions ESLint, Prettier et Ruff appliquent ces réglages à l'enregistrement.

---

## Compilation et publication

### Build local

```bash
cd odoo-manager-next && npm ci && npm run build:desktop && cd .. && sh scripts/build_local_desktop.sh
```

Les installateurs sont générés dans `odoo-manager-next/release/` : `.app` et `.dmg` sur macOS, `.deb` et `.AppImage` sur Linux, `.exe` NSIS sur Windows. Un Mac ne produit pas de manière fiable les installateurs Windows et Linux : ils sont construits par la CI.

### Numéro de version

Pour une nouvelle version, synchroniser le numéro dans tous les manifestes, puis commiter :

```bash
python3 scripts/set_app_version.py 0.8.0
```

### Build des trois plateformes

```bash
sh scripts/build_all_platforms.sh
```

Le script refuse de partir si le dépôt contient des changements non commités ou si la branche n'est pas synchronisée avec `origin`. Il vérifie le backend, les tests et le build Next.js, calcule le prochain tag `app-v<version>-buildN`, le pousse, attend la fin du workflow GitHub Actions puis télécharge les installateurs dans `dist/all-platforms/<tag>/` (avec GitHub CLI authentifié). Options utiles : `--tag`, `--local`, `--no-wait`, `--no-download`.

Chaque runner reconstruit le backend de sa plateforme, le démarre et contrôle `/api/health` avant de produire l'installateur. Sous Windows, le pipeline installe silencieusement le paquet NSIS, lance l'application installée, contrôle de nouveau l'API, puis relance l'installateur pendant que l'application est ouverte pour vérifier la mise à niveau. Les artefacts sont conservés un jour : télécharger les paquets à archiver avant leur expiration.

### Publier les installateurs sur GitLab

Les installateurs sont compilés par GitHub Actions puis téléchargés dans `dist/all-platforms/<tag>/`. Pour les rendre téléchargeables depuis GitLab :

```bash
GITLAB_TOKEN=$(security find-generic-password -a "$USER" -s sdk-local-manager-gitlab -w) \
UPDATE_SIGNING_KEY=$(security find-generic-password -a "$USER" -s sdk-local-manager-update-signing -w) \
./scripts/publish_gitlab_release.sh --tag app-v0.8.0-build5
```

Le script envoie les quatre installateurs (`.deb`, `.AppImage`, `.dmg`, `.exe`) dans le registre de paquets du projet, crée la Release et n'y attache que ces fichiers ; le backend Linux et l'image WSL, qui ne servent qu'à la compilation, sont ignorés. Le tag n'a pas besoin d'être poussé sur GitLab : la Release le crée à partir du commit local, qui doit déjà y être. Relancer le script sur une Release existante remet ses pièces jointes en conformité. `GITLAB_TOKEN` doit avoir le droit `api`.

Le script dépose aussi `update-manifest.json` (taille et empreinte SHA-512 de chaque installateur), qu'utilise la mise à jour en un clic. L'application télécharge sans identifiants : le registre de paquets du projet doit donc être lisible par tous (**Paramètres › Général › Visibilité, fonctionnalités du projet, permissions › Allow anyone to pull from package registry**). Le code reste privé ; seuls les installateurs deviennent téléchargeables. Tant que ce réglage est désactivé, ou pour une version publiée sans manifeste, l'application propose seulement le lien vers la Release.

Le manifeste est signé (`update-manifest.json.sig`, Ed25519) : l'application refuse une mise à jour dont la signature ne correspond pas à la clé publique écrite dans `electron/updater.cjs`. Quelqu'un qui pourrait écrire dans le registre GitLab ne peut donc pas y substituer un autre programme. La clé privée reste dans le trousseau macOS de qui publie (`sdk-local-manager-update-signing`), avec une copie dans le gestionnaire de mots de passe : jamais dans le dépôt, GitLab ou la CI. Perdue, plus aucune mise à jour automatique ne passe : il faut alors une nouvelle paire, sa clé publique dans `updater.cjs` et une installation manuelle sur chaque poste. Une version publiée sans signature ne propose que le lien vers la Release.

### Build des trois plateformes avec GitLab CI

> Le pipeline ne se déclenche plus sur un tag `app-v*` : lance-le à la main (*Build › Pipelines › Exécuter le pipeline*). `scripts/build_all_platforms_gitlab.sh`, qui compte sur le tag pour démarrer le build, n'est donc plus utilisable tel quel.

```bash
GITLAB_TOKEN=<jeton> sh scripts/build_all_platforms_gitlab.sh
```

Même déroulé que le script GitHub, mais le tag est poussé sur le remote `gitlab` et compilé par `.gitlab-ci.yml`. Les numéros de build sont partagés : un numéro déjà utilisé sur GitHub n'est pas repris. `GITLAB_TOKEN` est un jeton d'accès personnel GitLab avec le droit `read_api` ; il sert à suivre le pipeline et à télécharger les installateurs dans `dist/all-platforms/<tag>/`. Sans lui, le script pousse le tag et donne l'adresse du pipeline.

Le pipeline a besoin de trois types de runners :

| Runner | Jobs | Prérequis |
| --- | --- | --- |
| Linux, exécuteur Docker | `wsl-image` (Docker-in-Docker, mode privilégié), `linux-backend`, `build-linux` | Aucun : les images sont téléchargées. |
| macOS, exécuteur shell, tag `macos` | `build-macos` | Node.js 22, Python 3.12, Git. |
| Windows, exécuteur shell PowerShell, tag `windows` | `build-windows` | Node.js 22, Python 3.12 (lanceur `py`), Git. Le test de l'installateur installe puis désinstalle l'application : machine de build dédiée. |

Les tags des runners macOS et Windows se changent avec les variables CI/CD `MACOS_RUNNER_TAG` et `WINDOWS_RUNNER_TAG`. Un job sans runner reste « en attente » : le script l'affiche tel quel.

### Builds macOS privés

Les paquets macOS sont signés ad hoc mais pas notarisés : après téléchargement, macOS peut les déclarer endommagés. Glisser l'application dans **Applications**, puis retirer la quarantaine :

```bash
sh scripts/macos_allow_private_build.sh
```

Seule la première installation demande cette étape : une mise à jour faite depuis l'application n'est pas mise en quarantaine.

Une distribution sans alerte demandera un certificat Apple Developer ID et la notarisation du DMG ; les certificats seront injectés par les secrets de la CI, jamais commités.

---

## Dépannage

| Symptôme | Piste |
| --- | --- |
| « Service local indisponible » | Le backend n'a pas démarré ou le port est pris : consulter `backend.log` dans le dossier des journaux. |
| Docker signalé arrêté | Lancer Docker Desktop (bouton **Ouvrir Docker**) puis **Actualiser**. Sous Windows, relancer la préparation du poste si l'environnement Linux est indisponible. |
| Échec du clonage GitLab | Vérifier que la clé SSH publique est enregistrée sur GitLab et que le port `10022` est joignable. |
| Port 80 occupé sous Windows | Un ancien Traefik de Docker Desktop tient le port : l'application propose de l'arrêter. |
| Liens d'addons illisibles sous Windows (`WinError 1920`), liste des modules très lente | Liens créés par WSL par une ancienne version, sans le mode développeur. Un bandeau propose **Convertir les liens** : activer le mode développeur Windows (Paramètres > Système > Espace développeurs), arrêter le projet, puis convertir. Une conversion interrompue se reprend depuis le même bandeau. |
| `Bad Gateway` à l'ouverture d'Odoo | Odoo s'initialise encore : suivre les logs du projet. |

Le journal des erreurs de l'application regroupe les erreurs de l'interface, de l'API et des actions, avec leur trace.

---

## Documentation complémentaire

- [docs/api-locale.md](docs/api-locale.md) : API locale pour les intégrateurs : version, contrat publié, lancement et suivi des actions.
- [docs/electron.md](docs/electron.md) : application de bureau Electron : sécurité, backend embarqué, construction et distribution.
- [wsl/README.md](wsl/README.md) : environnement Linux « SDK-Manager » sous Windows et migration des projets.
- [archive/cli/README.md](archive/cli/README.md) : ancien menu en ligne de commande, archivé.

## Identité

Le produit se nomme **SDK Local Manager** et suit la charte Sudokeys Glow : noir, orange `#F4791F`, surfaces chaudes et halos discrets, thème sombre par défaut. Les identifiants techniques (dossiers de configuration « Odoo Manager », nom du backend) restent inchangés pour préserver la compatibilité.
