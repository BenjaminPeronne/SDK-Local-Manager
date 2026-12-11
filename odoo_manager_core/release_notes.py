"""Nouveautés de chaque version, affichées dans l'application (À propos, annonce de mise à jour).

Une entrée par version publiée, la plus récente en tête : (version, date, (changements…)).
Chaque changement est une phrase courte, en français simple, du point de vue de l'utilisateur.
Un test exige une entrée pour la version de `version.py` : à compléter à chaque montée de version.

Le fichier n'est que des données : une version plus récente le lit depuis le dépôt sans l'exécuter
(voir `parse_release_notes`).
"""

import ast
import sys

RELEASE_NOTES = (
    (
        "0.70.0",
        "2026-12-11",
        (
            "Onglet Travaux : un bouton « Dossier » ouvre le dossier de la branche d’un ticket ou d’une tâche "
            "dans le Finder ou l’Explorateur, pour l’ouvrir ensuite dans VS Code.",
            "Réglages du projet : la ligne « Dossier du projet » ouvre le dossier du projet de la même façon.",
        ),
    ),
    (
        "0.69.0",
        "2026-12-10",
        (
            "Onglet Travaux : quand la branche d’un ticket ou d’une tâche n’est dans aucun dépôt du projet, le "
            "gestionnaire la cherche aussi dans les autres dépôts GitLab du client et la télécharge pour ce "
            "travail ; ses modules remplacent alors ceux du projet qui portent le même nom.",
            "À la suppression du travail, ce dossier téléchargé n’est effacé que s’il ne contient aucun "
            "changement qui n’a pas encore été envoyé sur GitLab.",
        ),
    ),
    (
        "0.68.1",
        "2026-12-09",
        (
            "La box IoT virtuelle d’un projet Odoo 20.0 se connecte maintenant à sa base : elle ne s’arrête "
            "plus sur les terminaux de paiement Six et Worldline, prévus pour la seule box physique, et se "
            "présente à Odoo sous un numéro de série lisible.",
        ),
    ),
    (
        "0.68.0",
        "2026-12-09",
        (
            "La box IoT virtuelle fonctionne aussi avec les projets Odoo 20.0 : elle se relie à la base comme "
            "le fait l’assistant « Connecter une IoT Box » d’Odoo.",
        ),
    ),
    (
        "0.67.0",
        "2026-12-08",
        (
            "Nouvel onglet Travaux : à partir du numéro d’un ticket d’assistance ou d’une tâche de projet, le "
            "gestionnaire retrouve sa branche, la lance sur son propre serveur Odoo à côté de celui de dev et "
            "met à jour les modules qu’elle modifie.",
        ),
    ),
    (
        "0.66.2",
        "2026-12-08",
        (
            "La recherche du paquet Python qui empêche Odoo de démarrer reconnaît aussi les chemins écrits à "
            "la manière de Windows, ce qui débloque la publication de la version Windows du gestionnaire.",
        ),
    ),
    (
        "0.66.1",
        "2026-12-08",
        (
            "Quand l’installation d’un paquet Python remplace un paquet dont Odoo a besoin et l’empêche de "
            "démarrer, le gestionnaire remet seul la version prévue par Odoo, la note dans le projet et relance "
            "Odoo.",
            "Une page de connexion introuvable au démarrage est reconnue comme une panne d’Odoo, avec son "
            "journal, au lieu d’être imputée à Traefik.",
        ),
    ),
    (
        "0.66.0",
        "2026-12-08",
        (
            "La notification de lancement d’une action devient sa notification de fin, au lieu d’en ajouter "
            "une seconde ; les notifications liées tiennent sur quatre lignes au plus.",
            "Quand un paquet Python demandé par un module n’existe pas pour le Python de cette version "
            "d’Odoo, le message le dit et indique quoi faire du module, au lieu de proposer une installation "
            "qui ne pourra pas aboutir.",
        ),
    ),
    (
        "0.65.0",
        "2026-12-08",
        (
            "Après la neutralisation d’une base, le journal liste les accès à des services extérieurs encore "
            "remplis (jetons, clés, mots de passe de connecteurs) et les modules installés dont le code manque "
            "au projet, que la neutralisation d’Odoo n’a pas pu traiter. Rien n’est effacé : à vérifier avant "
            "les essais.",
            "Quand un module demande une autre version d’un paquet Python que celle installée, la version "
            "demandée est installée automatiquement, aussi à l’ouverture et à la neutralisation d’une base.",
            "Le détail d’une opération en erreur est plus court : l’erreur lisible et sa cause probable "
            "d’abord, le message complet replié.",
        ),
    ),
    (
        "0.64.0",
        "2026-12-08",
        (
            "Quand une installation est refusée parce qu’un module coché a besoin d’un module absent du projet, "
            "un bouton relance l’installation des autres modules sans lui.",
            "Une installation de plus de trois modules affiche un titre court, avec leur nombre ; la liste "
            "complète reste dans le détail de l’action.",
            "Avec Odoo 18, un paquet Python manquant est maintenant reconnu sous son vrai nom. La ligne "
            "« External » ajoutée par erreur à la liste des paquets du projet est retirée automatiquement.",
        ),
    ),
    (
        "0.63.0",
        "2026-12-08",
        (
            "Pour Noël, un petit tapis de neige se pose en bas de l’écran d’accueil.",
            "Sur un petit écran ou un écran agrandi par Windows (125 %, 150 %…), la fenêtre tient dans l’écran "
            "et l’affichage n’est plus grossi. Un zoom fait par erreur avec Ctrl et la molette est aussi effacé.",
            "Quand une clé manque pour parler au service local, l’application l’explique au lieu de dire que "
            "le service est arrêté.",
        ),
    ),
    (
        "0.62.0",
        "2026-12-08",
        (
            "Dans les réglages d’un projet, tu vois et modifies ses paquets Python : ajoute un paquet ou change "
            "sa version, puis enregistre pour l’installer tout de suite.",
            "La ligne « google » ajoutée par erreur par d’anciennes versions est retirée automatiquement : ce "
            "paquet n’a rien à voir avec les outils Google.",
            "Pour Noël, les flocons tombent sur plusieurs plans et un tapis de neige se forme en bas de l’écran "
            "d’accueil, sans ralentir l’application.",
            "Quand la clé d’accès au service local manque, l’application l’explique au lieu de dire que le "
            "service est arrêté.",
        ),
    ),
    (
        "0.61.2",
        "2026-12-08",
        (
            "Le passage d’un projet à une version de Python plus récente fonctionne maintenant : quand un "
            "paquet n’existe pas dans sa version d’origine pour ce Python, la version la plus proche est "
            "installée et le journal l’indique.",
        ),
    ),
    (
        "0.61.1",
        "2026-12-07",
        (
            "Quand la dernière version d’un paquet Python installé automatiquement ne fonctionne pas avec le "
            "Python du projet, une version plus ancienne est installée à sa place : la base s’ouvre au lieu "
            "de rester en erreur.",
        ),
    ),
    (
        "0.61.0",
        "2026-12-07",
        (
            "Dans les réglages d’un projet, tu peux choisir une version de Python plus récente quand un module "
            "la demande : la base s’ouvre au lieu de rester en erreur.",
        ),
    ),
    (
        "0.60.2",
        "2026-12-07",
        (
            "Quand une base a besoin d’un outil Google (Drive, Cloud, connexion Google…), le bon paquet est "
            "installé automatiquement : la base s’ouvre au lieu de rester en erreur.",
        ),
    ),
    (
        "0.60.1",
        "2026-12-07",
        (
            "Quand un module demande un autre module absent du projet, l’installation s’arrête avant de couper "
            "Odoo et dit quel module décocher.",
            "Le menu « Ajouter des modules » propose de nouveau « Ajouter un pauvre zip ».",
        ),
    ),
    (
        "0.60.0",
        "2026-12-07",
        (
            "L’import de modules depuis un dépôt accepte aussi un lien GitHub, par exemple "
            "https://github.com/OCA/pos : un dépôt public s’importe sans clé de connexion.",
        ),
    ),
    (
        "0.59.1",
        "2026-12-03",
        (
            "L’application reste fluide pendant le journal Odoo en direct et pendant les actions : l’écran ne se "
            "redessine plus en continu, et seules les 1 000 dernières lignes d’une action s’affichent (« Copier » "
            "garde tout).",
            "Les onglets Modules et Bases s’ouvrent plus vite, et la préparation d’une mise à jour ne vérifie plus "
            "que la base concernée.",
            "L’application démarre plus légère, et sous Windows sa fenêtre n’attend plus l’environnement Linux plus "
            "de quelques secondes.",
        ),
    ),
    (
        "0.59.0",
        "2026-12-03",
        (
            "Quand une action échoue, l’onglet Activité montre tout de suite son détail et propose de copier le "
            "rapport ; le bandeau d’erreur peut se fermer.",
            "Les actions sensibles sur une base (mot de passe administrateur, utilisateur de recette, base expirée, "
            "traductions) disent ce qui change ou se perd et ne partent plus deux fois sur un double clic.",
            "Revenir à la version du dépôt d’un module demande une confirmation qui liste les modules concernés.",
            "Supprimer une section de la barre latérale peut s’annuler, et la suppression d’un projet guide mieux la "
            "saisie de son nom.",
            "Les Paramètres affichent leurs erreurs en entier, disent que chaque réglage s’enregistre tout seul et "
            "proposent de redémarrer après un changement de port.",
            "Dans la liste des modules, la case générale sélectionne tous les modules affichés, et un dépôt replié "
            "indique combien de ses modules sont cochés.",
            "Partout, des mots plus simples : états des modules traduits, plus de jargon technique, et le détail "
            "technique rangé dans un repli quand il reste utile.",
        ),
    ),
    (
        "0.58.7",
        "2026-12-03",
        (
            "L’assistant d’accueil sépare ce qui est obligatoire pour créer un projet de ce qui peut attendre : "
            "Docker et l’accès dans le navigateur ne s’affichent plus en alerte tant qu’ils manquent.",
        ),
    ),
    (
        "0.58.6",
        "2026-12-03",
        (
            "Un bouton grisé dit pourquoi juste en dessous : ce qui manque pour créer un premier projet, pourquoi "
            "Ouvrir Odoo attend, ce qui bloque la mise à jour complète.",
            "Le bouton Installer n’apparaît plus sur un module qu’Odoo ne peut pas installer.",
        ),
    ),
    (
        "0.58.5",
        "2026-12-03",
        (
            "Les fenêtres qui suppriment, désinstallent, neutralisent ou réinitialisent se présentent toutes de la "
            "même façon : ce que fait l’action, ce qui sera perdu, puis un bouton qui dit exactement ce qu’il fait.",
            "Désinstaller un module prévient que ses données seront effacées de la base.",
            "Un double clic ne lance plus deux fois une copie ou une suppression de base : le bouton se verrouille "
            "pendant l’envoi.",
            "Supprimer une base : le nom à recopier est affiché, et un message dit quand il ne correspond pas encore.",
        ),
    ),
    (
        "0.58.4",
        "2026-12-03",
        (
            "Pour supprimer aussi tes projets en désinstallant, il faut écrire SUPPRIMER : un double clic ne suffit plus.",
            "Si l’application n’arrive pas à se retirer à la fin de la désinstallation, un message le dit.",
            "Le bouton Arrêter interrompt aussi l’attente du serveur de bases de données après un arrêt brutal.",
        ),
    ),
    (
        "0.58.3",
        "2026-12-03",
        (
            "La désinstallation ne peut plus effacer ton dossier personnel, même avec un dossier de réglages "
            "choisi à la main.",
            "La suppression d’une base restée incomplète accepte tous les noms de base sans risque d’erreur.",
        ),
    ),
    (
        "0.58.2",
        "2026-12-02",
        (
            "Le démarrage d’un projet reprend automatiquement si Docker laisse le conteneur Odoo sous un nom temporaire.",
        ),
    ),
    (
        "0.58.1",
        "2026-12-02",
        (
            "Les libellés longs restent lisibles dans les menus déroulants, même dans une fenêtre étroite.",
            "Dans l'onglet Activité, survoler « Copier le journal » ne fait plus apparaître de barre de défilement.",
        ),
    ),
    (
        "0.58.0",
        "2026-12-02",
        (
            "Restaurer une base est plus simple : glisse le fichier ZIP dans la fenêtre, le nom de la base est "
            "proposé d'après la sauvegarde, et ce qui manque encore est indiqué à côté du bouton.",
            "Une seule action principale en orange par écran ; les suppressions ne passent en rouge plein qu'au "
            "moment de les confirmer.",
            "Les boutons et onglets grossissent légèrement au survol, pour voir d'un coup d'œil ce qui se clique.",
            "Chaque fenêtre a son bouton Annuler et garde ses boutons visibles en bas, même quand elle défile.",
            "L'onglet Activité liste les actions plus clairement, avec le résumé et la durée de chaque étape d'une "
            "restauration.",
            "Les sections de projets peuvent prendre une couleur, et les flèches du clavier choisissent la source "
            "d'un nouveau projet.",
        ),
    ),
    (
        "0.57.0",
        "2026-12-02",
        (
            "Les Paramètres s'ouvrent en page pleine et chaque réglage s'enregistre dès qu'il est modifié, "
            "sans bouton Enregistrer ; le thème clair, sombre ou du système se choisit dans Général.",
            "L'onglet Modules est plus lisible : une seule barre de recherche et de filtres, le bouton Mettre à jour "
            "seulement pour les modules qui l'attendent, et les dépôts rangés par défaut.",
            "La base de travail se choisit directement dans l'en-tête du projet, et les onglets ne se chevauchent "
            "plus sur les fenêtres étroites.",
            "L'écran d'accueil reste lisible à toutes les largeurs, et les projets peuvent être créés en une seule "
            "étape (option dans Apparence).",
            "Une restauration interrompue attend la fin de la remise en ordre du serveur des bases avant d'effacer "
            "la base incomplète.",
        ),
    ),
    (
        "0.56.2",
        "2026-11-30",
        (
            "Traefik démarre de nouveau après le déplacement du dossier docker-local-tools : l'ancienne copie "
            "arrêtée est remplacée automatiquement au lieu de bloquer l'installation.",
        ),
    ),
    (
        "0.56.1",
        "2026-11-27",
        (
            "Un projet dont le dossier a été déplacé redémarre de nouveau : ses conteneurs sont recréés au nouvel "
            "emplacement, sans toucher aux bases ni aux fichiers.",
        ),
    ),
    (
        "0.56.0",
        "2026-11-26",
        (
            "Modules : quand des modules attendent une mise à jour, un bouton « Mettre à jour » les met tous à jour "
            "en un clic. Des pastilles montrent combien de modules sont installés, à mettre à jour ou disponibles.",
            "Modules : la base, la recherche et les filtres tiennent sur une seule ligne, même sur un petit écran.",
            "La liste des projets à gauche peut être repliée pour laisser plus de place au projet ouvert.",
            "Les messages d'information en haut de l'écran prennent moins de place, et l'accueil et les réglages "
            "du projet sont plus lisibles.",
        ),
    ),
    (
        "0.55.0",
        "2026-11-26",
        (
            "Paramètres › Avancé › Désinstaller retire l'application de l'ordinateur, avec ce qu'elle a installé et "
            "ses réglages. Vos projets restent sur le disque, sauf si vous cochez la case pour les supprimer aussi.",
        ),
    ),
    (
        "0.54.0",
        "2026-11-26",
        ("Dans la liste des bases, vous pouvez en cocher plusieurs et les supprimer en une seule fois.",),
    ),
    (
        "0.53.2",
        "2026-11-23",
        (
            "« Ouvrir sur mobile » donne toujours l’adresse actuelle du poste : après un changement de Wi-Fi, "
            "le QR code menait à une ancienne adresse et la page restait noire sur le téléphone.",
            "Avant de changer de branche d’un dépôt, les fichiers ajoutés depuis la dernière sauvegarde sont eux "
            "aussi mis de côté ou abandonnés, selon ton choix.",
        ),
    ),
    (
        "0.53.1",
        "2026-11-18",
        (
            "L’application interroge moins souvent l’ordinateur quand tout est à jour : elle reste plus légère "
            "lorsqu’elle est ouverte longtemps.",
            "L’IoT Box reste reliée à sa base après l’ouverture d’Odoo dans le navigateur : avant, elle cherchait "
            "la base à une adresse qu’elle ne pouvait pas joindre et les appareils ne répondaient plus.",
            "Sous Windows, quand un autre programme répond déjà à l’adresse des projets, l’application en choisit "
            "une autre toute seule : avant, l’ouverture du projet échouait en accusant sa configuration.",
        ),
    ),
    (
        "0.53.0",
        "2026-11-18",
        (
            "Les projets se rangent dans des sections que l’on peut replier, trier et remplir en les glissant.",
            "Avant de changer de branche ou de mettre à jour un dépôt, l’application demande s’il faut mettre "
            "de côté ou abandonner les fichiers modifiés.",
        ),
    ),
    (
        "0.52.0",
        "2026-11-17",
        (
            "Les nouveautés de chaque version se lisent dans « À propos », et avant d’installer une mise à jour.",
            "Le bouton pour éteindre un projet a le même format que celui pour l’allumer, en rouge.",
            "La pastille « Docker » ouvre la fenêtre « Ressources » : le chemin du dossier des projets reste lisible.",
            "Dans les fenêtres où l’on tape un texte, comme le nom d’une base à supprimer, la touche Entrée valide.",
            "Correctif de sécurité de l’interface.",
        ),
    ),
    (
        "0.51.0",
        "2026-11-17",
        (
            "La fenêtre « Ressources » montre la charge sur tout l’ordinateur, la part prise par chaque projet, "
            "depuis quand il est allumé et dans combien de temps il sera éteint automatiquement.",
        ),
    ),
    (
        "0.50.2",
        "2026-11-17",
        ("Sous Windows, le téléphone ouvre de nouveau Odoo par l’accès mobile.",),
    ),
    (
        "0.50.1",
        "2026-11-17",
        (
            "Sous Windows, l’accès mobile utilise la bonne adresse Wi-Fi et explique quoi vérifier "
            "si le téléphone n’ouvre pas la page.",
        ),
    ),
    (
        "0.50.0",
        "2026-11-17",
        (
            "Nouvelle fenêtre « Ressources » : ce que chaque projet allumé prend sur l’ordinateur, "
            "avec un bouton pour l’éteindre.",
            "Les projets allumés depuis plus de 8 heures s’éteignent d’eux-mêmes (désactivable dans les paramètres).",
            "Un projet allumé en dehors du gestionnaire démarre aussi Odoo, au lieu de rester affiché éteint.",
            "Un bouton pour éteindre un projet apparaît au survol de la liste.",
        ),
    ),
    (
        "0.49.3",
        "2026-11-17",
        ("Les sauvegardes récentes se restaurent de nouveau sur les projets plus anciens.",),
    ),
    (
        "0.49.2",
        "2026-11-17",
        (
            "Le mode hors ligne explique qu’Odoo ne remarque la coupure qu’au clic suivant "
            "et ne garde que les écrans déjà ouverts.",
        ),
    ),
    (
        "0.49.1",
        "2026-11-17",
        ("Les bases locales n’affichent plus l’avertissement d’abonnement d’Odoo et ne contactent plus odoo.com.",),
    ),
    (
        "0.49.0",
        "2026-11-16",
        ("Le mode hors ligne se teste sur une adresse à part, réellement coupée du réseau.",),
    ),
    (
        "0.48.12",
        "2026-11-16",
        ("Les rapports PDF gardent leur mise en page, sur les nouvelles bases comme sur les anciennes.",),
    ),
    (
        "0.48.11",
        "2026-11-16",
        ("Mettre à jour plusieurs bases d’un coup ne relance Odoo qu’une seule fois : c’est plus rapide.",),
    ),
    (
        "0.48.10",
        "2026-11-16",
        ("Le menu du test hors ligne s’appelle « Mode hors ligne » et explique quand les pages se coupent.",),
    ),
    (
        "0.48.9",
        "2026-11-13",
        ("Un projet allumé sans Odoo reste au-dessus des projets éteints dans la liste.",),
    ),
    (
        "0.48.8",
        "2026-11-13",
        (
            "Sous Linux, la corbeille se vide sans demander le mot de passe administrateur.",
            "Sans carte graphique, les animations décoratives sont retirées pour garder la fenêtre fluide.",
        ),
    ),
    (
        "0.48.7",
        "2026-11-13",
        ("Sous Linux, la taille de la corbeille compte tous les dossiers.",),
    ),
    (
        "0.48.6",
        "2026-11-13",
        (
            "Sous Linux, la taille des bases et de leurs fichiers est mesurée correctement.",
            "Les conseils de mémoire s’appliquent aussi aux ordinateurs Linux équipés de Docker Desktop.",
        ),
    ),
    (
        "0.48.5",
        "2026-11-12",
        (
            "L’utilisateur de test a une adresse e-mail : Odoo peut publier dans le fil de discussion.",
            "L’état des projets s’affiche correctement quand plusieurs moteurs Docker sont installés.",
        ),
    ),
    (
        "0.48.4",
        "2026-11-12",
        (
            "La gestion des bases d’Odoo n’est plus ouverte aux appareils du Wi-Fi.",
            "Quand le dossier des projets est vide, le gestionnaire propose celui où des projets tournent déjà.",
        ),
    ),
    (
        "0.48.3",
        "2026-11-12",
        ("La barre de progression avance pendant la dernière étape d’une restauration.",),
    ),
    (
        "0.48.2",
        "2026-11-12",
        (
            "Une base s’ouvre sur un téléphone en scannant un QR code.",
            "Supprimer une base ne touche plus aux fichiers des autres bases.",
            "Les boutons Mobile et Actions ne chevauchent plus les colonnes de la liste des bases.",
        ),
    ),
    (
        "0.48.0",
        "2026-11-06",
        ("Nouveau : tester le mode hors ligne et ouvrir Odoo sur un téléphone.",),
    ),
    (
        "0.47.6",
        "2026-11-06",
        ("L’IoT Box virtuelle attend plus longtemps au démarrage et dit pourquoi elle a échoué.",),
    ),
    (
        "0.47.5",
        "2026-11-06",
        ("L’IoT Box virtuelle tourne avec moins de droits et son journal est plus lisible.",),
    ),
    (
        "0.47.4",
        "2026-11-06",
        ("La recherche d’appareils de l’IoT Box ne bloque plus les imprimantes Zebra.",),
    ),
    (
        "0.47.3",
        "2026-11-06",
        ("Les tickets de caisse s’impriment sur les imprimantes d’étiquettes depuis l’IoT Box virtuelle.",),
    ),
    (
        "0.47.2",
        "2026-11-06",
        ("Les terminaux de paiement Ingenico sont joignables et la page de l’IoT Box s’affiche de nouveau.",),
    ),
    (
        "0.47.1",
        "2026-11-05",
        ("L’IoT Box virtuelle trouve les appareils du réseau.",),
    ),
    (
        "0.47.0",
        "2026-11-05",
        ("La liste des projets montre leur état par des pastilles et un bouton pour les allumer au survol.",),
    ),
    (
        "0.46.0",
        "2026-11-05",
        ("Nouveau : une IoT Box virtuelle à côté des projets (Odoo 17 à 19), reliée à une base.",),
    ),
    (
        "0.45.1",
        "2026-11-03",
        ("L’installation de l’accès web explique l’accès à GitLab dont elle a besoin.",),
    ),
    (
        "0.45.0",
        "2026-11-02",
        (
            "Les modules se filtrent par auteur, et le gestionnaire se souvient de l’onglet ouvert par projet.",
            "La version de chaque base est affichée.",
            "Effacer l’historique d’un projet ne touche plus aux autres projets.",
        ),
    ),
    (
        "0.44.0",
        "2026-11-02",
        (
            "Les projets favoris et les projets allumés passent en tête de liste.",
            "La liste des bases a son propre affichage, et le choix est retenu.",
            "Les mises à jour de l’application sont vérifiées par une signature avant d’être installées.",
        ),
    ),
)


def release_notes_payload(notes=RELEASE_NOTES):
    """Forme JSON des nouveautés : [{"version", "date", "items"}], la plus récente en tête."""
    return [{"version": version, "date": date, "items": list(items)} for version, date, items in notes]


def parse_release_notes(source):
    """Nouveautés lues dans le texte de ce fichier sans l'exécuter ; vide s'il est illisible.

    Sert pour une version plus récente, lue depuis le dépôt : seule la valeur littérale de
    `RELEASE_NOTES` est évaluée.
    """
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return ()
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "RELEASE_NOTES" for target in node.targets
        ):
            try:
                notes = ast.literal_eval(node.value)
            except (ValueError, SyntaxError):
                return ()
            if isinstance(notes, tuple) and all(
                isinstance(entry, tuple)
                and len(entry) == 3
                and isinstance(entry[0], str)
                and isinstance(entry[1], str)
                and isinstance(entry[2], tuple)
                and all(isinstance(item, str) for item in entry[2])
                for entry in notes
            ):
                return notes
            return ()
    return ()


def release_notes_markdown(version, notes=RELEASE_NOTES):
    """Description d'une Release GitLab : la liste des changements de `version`."""
    for entry_version, _date, items in notes:
        if entry_version == version:
            return "\n".join(f"- {item}" for item in items)
    raise KeyError(version)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage : python3 -m odoo_manager_core.release_notes <version>")
    try:
        print(release_notes_markdown(sys.argv[1]))
    except KeyError:
        raise SystemExit(
            f"Aucune nouveauté pour la version {sys.argv[1]} dans odoo_manager_core/release_notes.py."
        ) from None
