import type { InstallGuide, Project, ProjectDiagnostics } from "@/lib/types";

export function offlineDockerGuide(): InstallGuide {
  const platform = typeof navigator === "undefined" ? "" : navigator.userAgent.toLowerCase();
  if (platform.includes("windows")) {
    return {
      title: "Installer Docker Desktop pour Windows",
      download_url: "https://www.docker.com/products/docker-desktop/",
      install_url: "https://docs.docker.com/desktop/setup/install/windows-install/",
      steps: [
        "Télécharge Docker Desktop pour Windows depuis le site officiel Docker.",
        "Installe Docker Desktop avec le backend WSL 2 activé.",
        "Redémarre Windows si demandé, lance Docker Desktop, puis clique sur Actualiser.",
      ],
    };
  }
  if (platform.includes("mac")) {
    return {
      title: "Installer Docker Desktop pour Mac",
      download_url: "https://www.docker.com/products/docker-desktop/",
      install_url: "https://docs.docker.com/desktop/setup/install/mac-install/",
      steps: [
        "Télécharge Docker Desktop pour Mac depuis le site officiel Docker.",
        "Ouvre le fichier .dmg, place Docker dans Applications, puis lance Docker Desktop.",
        "Attends que Docker soit démarré, puis clique sur Actualiser.",
      ],
    };
  }
  return {
    title: "Installer Docker",
    download_url: "https://www.docker.com/products/docker-desktop/",
    install_url: "https://docs.docker.com/desktop/setup/install/linux/",
    steps: [
      "Installe Docker Desktop ou Docker Engine selon ta distribution.",
      "Lance Docker et vérifie que la commande docker info répond.",
      "Reviens dans le gestionnaire puis clique sur Actualiser.",
    ],
  };
}

export function formatDiagnostics(payload: ProjectDiagnostics) {
  const lines = [
    `Diagnostic projet: ${payload.project}`,
    `Docker: ${payload.docker_ok ? "ok" : "indisponible"}`,
    `Odoo: ${payload.odoo_status || "-"}`,
    `PostgreSQL: ${payload.postgres_status || "-"}`,
    "",
  ];

  if (payload.databases?.length) {
    lines.push("Bases:");
    for (const database of payload.databases) {
      lines.push(`- ${database.name}`);
      if (database.filestore) {
        lines.push(
          `  Filestore: ${database.filestore.actual}/${database.filestore.referenced_unique} fichier(s) unique(s) présents`,
        );
        lines.push(`  Fichiers manquants: ${database.filestore.missing}`);
        lines.push(`  Chemin: ${database.filestore.path}`);
      }
    }
    lines.push("");
  }

  lines.push("Points détectés:");
  for (const issue of payload.issues || []) {
    lines.push(`[${issue.severity.toUpperCase()}] ${issue.title}`);
    if (issue.details) lines.push(issue.details);
    for (const item of issue.items || []) {
      lines.push(`  - ${item}`);
    }
    lines.push("");
  }

  return lines.join("\n").trim();
}

/**
 * Conteneur Odoo démarré mais sans serveur Odoo : redémarré hors du gestionnaire (Docker Desktop
 * relancé, `docker compose start`), il ne relance pas Odoo, et Traefik répond 502 Bad Gateway.
 */
export function odooServerStopped(project?: Pick<Project, "odoo_status" | "odoo_server">) {
  return project?.odoo_status === "running" && project.odoo_server === "stopped";
}

/**
 * Rang d'un projet dans la liste, à favori égal : Odoo démarré (ou en cours de démarrage) d'abord,
 * puis conteneur allumé sans serveur Odoo (`docker compose up` à la main, Docker relancé), puis le reste.
 */
export function projectListRank(project: Pick<Project, "odoo_status" | "odoo_server">, starting = false) {
  if (starting || (project.odoo_status === "running" && !odooServerStopped(project))) return 2;
  return project.odoo_status === "running" ? 1 : 0;
}

export function firstOdooDatabase(project?: Project) {
  return project?.databases?.find((db) => db !== "postgres") || "";
}

export function runningProjectDatabaseCount(project: Pick<Project, "odoo_status" | "postgres_status" | "databases">) {
  if (project.odoo_status !== "running" || project.postgres_status !== "running") return null;
  return project.databases.filter((db) => db !== "postgres").length;
}

/** `1` active le mode développeur d'Odoo, `assets` sert en plus les fichiers JS et CSS non minifiés. */
export type OdooDebugMode = "1" | "assets";

export function odooAccessUrl(project?: Project, db?: string, debug?: OdooDebugMode) {
  if (!project?.url) return "#";
  const database = db && db !== "postgres" ? db : "";
  if (!database && !debug) return project.url;
  const params = new URLSearchParams();
  if (database) params.set("db", database);
  if (debug) params.set("debug", debug);
  try {
    const url = new URL("/web", project.url);
    url.search = params.toString();
    return url.toString();
  } catch {
    return `${project.url.replace(/\/$/, "")}/web?${params.toString()}`;
  }
}

/** `/mnt/d/Projets` → `D:\\Projets` : un chemin du disque Windows, affiché comme Windows l'écrit. */
export function windowsPathFromMount(path: string) {
  const match = /^\/mnt\/([a-z])(?:\/(.*))?$/i.exec(path);
  if (!match) return path;
  return `${match[1].toUpperCase()}:\\${(match[2] || "").replace(/\//g, "\\")}`;
}

/** Section de la liste des projets, rangée dans les préférences du navigateur (une liste par dossier de projets). */
export type ProjectSection = { id: string; name: string; projects: string[]; collapsed: boolean; color?: string };

/**
 * Répartit les projets entre les sections, puis un dernier groupe `section: null` pour les projets
 * non rangés (qui gardent l'ordre reçu). Dans une section, l'ordre est celui choisi en glissant les
 * projets. Les noms de projets disparus sont ignorés.
 */
export function groupProjectsBySection<P extends { name: string }>(projects: P[], sections: ProjectSection[]) {
  const byName = new Map(projects.map((project) => [project.name, project]));
  const filed = new Set<string>();
  const groups = sections.map((section) => {
    const names = section.projects.filter((name) => byName.has(name) && !filed.has(name));
    for (const name of names) filed.add(name);
    return { section, projects: names.map((name) => byName.get(name) as P) };
  });
  return [...groups, { section: null, projects: projects.filter((project) => !filed.has(project.name)) }];
}

/**
 * Range un projet dans une section (ou nulle part avec `null`), avant le projet `before` s'il s'y
 * trouve, sinon en dernier : il quitte toujours sa place précédente.
 */
export function moveProjectToSection(
  sections: ProjectSection[],
  project: string,
  sectionId: string | null,
  before?: string,
) {
  return sections.map((section) => {
    const projects = section.projects.filter((name) => name !== project);
    if (section.id !== sectionId) return { ...section, projects };
    const index = before ? projects.indexOf(before) : -1;
    projects.splice(index < 0 ? projects.length : index, 0, project);
    return { ...section, projects };
  });
}
