"""Annexes de ticket : un second serveur Odoo du projet, sur la branche d'un ticket ou d'une tâche.

L'annexe reprend le code Odoo, la configuration et le PostgreSQL du projet ; seul le dépôt du ticket
change, sorti dans un worktree Git placé en tête des addons. Elle répond sur <ref>.<projet>.localhost,
à côté de dev.<projet>.localhost qui garde sa branche. Ici, les noms et la lecture des conteneurs ;
le lancement passe par les actions du serveur.
"""

import re
import shlex

ANNEX_PROJECT_LABEL = "sdk.annex.project"
ANNEX_REF_LABEL = "sdk.annex.ref"
ANNEX_BRANCH_LABEL = "sdk.annex.branch"
ANNEX_DATABASE_LABEL = "sdk.annex.database"
ANNEX_WORKTREE_LABEL = "sdk.annex.worktree"
ANNEX_REPOSITORY_LABEL = "sdk.annex.repository"
ANNEX_MODULES_LABEL = "sdk.annex.modules"
ANNEX_ADDONS_MOUNT = "/mnt/annexe"

# ti<n> : ticket d'assistance, T<n> : tâche de projet (règle de nommage des branches Sudokeys).
REF_RE = re.compile(r"^(ti|t)(\d{1,12})$", re.IGNORECASE)
SUBJECT_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
HOST_RE = re.compile(r"Host\(`([^`]+)`\)")


def normalize_ref(value):
    """« TI1234 » → « ti1234 », « t42 » → « T42 » ; ValueError sinon."""
    match = REF_RE.match(str(value or "").strip())
    if not match:
        raise ValueError("Référence attendue : ti suivi du numéro du ticket, ou T suivi du numéro de la tâche.")
    prefix, number = match.groups()
    return ("ti" if prefix.lower() == "ti" else "T") + number


def branch_name(ref, subject=""):
    subject = str(subject or "").strip().lower()
    if subject and not SUBJECT_RE.match(subject):
        raise ValueError("Sujet de branche : mots en minuscules séparés par des tirets (ex. remise-client).")
    return f"{ref}-{subject}" if subject else ref


def annex_container(project, ref):
    return f"odoo-{project}-{ref.lower()}"


def annex_host(project, ref):
    return f"{ref.lower()}.{project}.localhost"


def annex_traefik_labels(project, ref, main_labels):
    """Labels Traefik du conteneur principal, recopiés sous le nom de l'annexe et son adresse."""
    container = annex_container(project, ref)
    labels = {}
    for key, value in (main_labels or {}).items():
        if not key.startswith("traefik."):
            continue
        key = key.replace(f"odoo-{project}", container)
        value = (
            str(value)
            .replace(f"odoo-{project}", container)
            .replace(f"`dev.{project}.localhost`", f"`{annex_host(project, ref)}`")
        )
        labels[key] = value
    return labels


def annex_odoo_arguments(addons_path, database):
    addons = ",".join([ANNEX_ADDONS_MOUNT, *(path for path in addons_path if path)])
    return [
        "-c",
        "/home/odoo/srv/conf/odoo.conf",
        f"--addons-path={addons}",
        "-d",
        database,
        f"--db-filter=^{re.escape(database)}$",
    ]


def annex_run_arguments(
    project,
    ref,
    branch,
    database,
    worktree,
    worktree_volume,
    repository,
    main,
    network,
    odoo_cli_function,
    modules=(),
    update_only=False,
):
    """`docker run` de l'annexe : image et dossiers montés du conteneur principal `main`, plus le worktree.

    `worktree` : chemin sur le poste, gardé en label ; `worktree_volume` : le même vu par Docker.
    `update_only` : passage unique qui met `modules` à jour dans la base puis s'arrête, avant le serveur.
    """
    labels = {
        ANNEX_PROJECT_LABEL: project,
        ANNEX_REF_LABEL: ref,
        ANNEX_BRANCH_LABEL: branch,
        ANNEX_DATABASE_LABEL: database,
        ANNEX_WORKTREE_LABEL: str(worktree),
        ANNEX_REPOSITORY_LABEL: str(repository),
        ANNEX_MODULES_LABEL: ",".join(modules),
        **annex_traefik_labels(project, ref, main["labels"]),
    }
    volumes = [f"{mount['source']}:{mount['destination']}" for mount in main["mounts"] if mount.get("type") == "bind"]
    odoo_arguments = annex_odoo_arguments(main["addons_path"], database)
    if update_only:
        odoo_arguments += ["-u", ",".join(modules), "--stop-after-init", "--no-http"]
    script = odoo_cli_function + "odoo_cli " + shlex.join(odoo_arguments)
    identity = ["--rm"] if update_only else ["--detach", "--name", annex_container(project, ref)]
    return [
        "run",
        *identity,
        "--network",
        network,
        *(() if update_only else (item for key, value in labels.items() for item in ("--label", f"{key}={value}"))),
        *(item for volume in volumes for item in ("--volume", volume)),
        "--volume",
        f"{worktree_volume}:{ANNEX_ADDONS_MOUNT}",
        main["image"],
        # Sans --logfile : le journal de l'annexe se lit par `docker logs`.
        "sh",
        "-c",
        script,
    ]


def command_database(command):
    """Base passée à Odoo par `-d`, `--database` ou `--db-filter=^base$` ; vide si absente."""
    try:
        tokens = shlex.split(command or "")
    except ValueError:
        tokens = str(command or "").split()
    database = ""
    for index, token in enumerate(tokens):
        if token in {"-d", "--database"} and index + 1 < len(tokens):
            return tokens[index + 1]
        if token.startswith("--database="):
            return token.partition("=")[2]
        if token.startswith("--db-filter=") and not database:
            database = token.partition("=")[2].strip("^$").replace("\\", "")
    return database


def project_annexes(containers, projects):
    """Annexes de chaque projet parmi `containers`, y compris celles lancées à la main.

    Une annexe est un conteneur Traefik qui répond sur <sous-domaine>.<projet>.localhost sans être
    le conteneur odoo-<projet>. `containers` : dicts name, state, labels, mounts, command.
    """
    projects = set(projects)
    found = {}
    for container in containers:
        labels = container.get("labels") or {}
        rules = " ".join(str(value) for key, value in labels.items() if key.endswith(".rule"))
        for host in HOST_RE.findall(rules):
            sub, _, rest = host.partition(".")
            project = rest.removesuffix(".localhost")
            if project not in projects or not rest.endswith(".localhost") or container["name"] == f"odoo-{project}":
                continue
            extra = [
                mount
                for mount in container.get("mounts") or []
                if mount.get("source") and not str(mount.get("destination") or "").startswith("/home/odoo/srv")
            ]
            found.setdefault(project, []).append(
                {
                    "container": container["name"],
                    "ref": labels.get(ANNEX_REF_LABEL) or sub,
                    "host": host,
                    "state": container.get("state") or "absent",
                    "database": labels.get(ANNEX_DATABASE_LABEL) or command_database(container.get("command")),
                    "branch": labels.get(ANNEX_BRANCH_LABEL, ""),
                    "source": labels.get(ANNEX_WORKTREE_LABEL) or (extra[0]["source"] if extra else ""),
                    "repository": labels.get(ANNEX_REPOSITORY_LABEL, ""),
                    "modules": [name for name in labels.get(ANNEX_MODULES_LABEL, "").split(",") if name],
                    "managed": ANNEX_PROJECT_LABEL in labels,
                }
            )
            break
    for annexes in found.values():
        annexes.sort(key=lambda annex: annex["ref"].lower())
    return found


REMOTE_HEAD_LINE_RE = re.compile(r"^[0-9a-f]{40}\s+refs/heads/(\S+)$")


def ref_matches(branch, ref):
    """`ti1234` désigne `ti1234` et `ti1234-<sujet>`, sans tenir compte de la casse ; pas `ti12345`."""
    branch, ref = branch.lower(), ref.lower()
    return branch == ref or branch.startswith(f"{ref}-")


def ticket_branches(ls_remote_output, local_branches, ref):
    """Branches du ticket : celles du serveur (`git ls-remote`), puis celles restées sur le poste."""
    remote = [
        match.group(1)
        for line in str(ls_remote_output or "").splitlines()
        if (match := REMOTE_HEAD_LINE_RE.match(line.strip()))
    ]
    found = [{"branch": name, "remote": True} for name in remote if ref_matches(name, ref)]
    known = {item["branch"] for item in found}
    found += [
        {"branch": name, "remote": False} for name in local_branches if ref_matches(name, ref) and name not in known
    ]
    return sorted(found, key=lambda item: item["branch"].lower())


def changed_modules(paths, is_module):
    """Modules touchés par une liste de fichiers modifiés (`git diff --name-only`), au premier niveau du dépôt."""
    return sorted({path.split("/", 1)[0] for path in paths if "/" in path and is_module(path.split("/", 1)[0])})
