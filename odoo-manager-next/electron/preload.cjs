const { contextBridge, ipcRenderer } = require("electron");

// L'environnement Linux n'existe que sous Windows : ailleurs, l'interface ne doit même pas
// voir ces capacités, sinon elle propose de préparer un poste qui n'a pas de WSL.
const wslCapabilities =
  process.platform !== "win32"
    ? {}
    : {
        wslStatus: () => ipcRenderer.invoke("sdk:wsl-status"),
        wslInstallWsl: () => ipcRenderer.invoke("sdk:wsl-install-wsl"),
        wslPrepare: () => ipcRenderer.invoke("sdk:wsl-prepare"),
        wslPreparation: () => ipcRenderer.invoke("sdk:wsl-preparation"),
        wslLegacyWorkspace: () => ipcRenderer.invoke("sdk:wsl-legacy-workspace"),
        wslImportSshKey: () => ipcRenderer.invoke("sdk:wsl-import-ssh-key"),
        wslOpenEditor: (project) => ipcRenderer.invoke("sdk:wsl-open-editor", project),
        wslOpenExplorer: (project) => ipcRenderer.invoke("sdk:wsl-open-explorer", project),
        wslApplyResources: (resources) => ipcRenderer.invoke("sdk:wsl-apply-resources", resources),
        wslLanRelay: (url) => ipcRenderer.invoke("sdk:wsl-lan-relay", url),
        wslLanRelayStop: () => ipcRenderer.invoke("sdk:wsl-lan-relay-stop"),
        wslLanFirewall: () => ipcRenderer.invoke("sdk:wsl-lan-firewall"),
        wslLanFirewallAllow: () => ipcRenderer.invoke("sdk:wsl-lan-firewall-allow"),
        // Avancement de la préparation. Seule la charge utile passe au rendu, jamais l'événement IPC.
        onWslProgress: (callback) => {
          const listener = (_event, step) => callback(step);
          ipcRenderer.on("sdk:wsl-progress", listener);
          return () => ipcRenderer.removeListener("sdk:wsl-progress", listener);
        },
      };

// Sans carte graphique (fréquent sous Linux), l'interface coupe ses animations et son flou. L'état
// arrive après le premier dessin ; il est aussi redemandé au chargement, s'il était déjà connu.
function applyReducedEffects(reduced) {
  if (reduced) document.documentElement.dataset.effects = "reduced";
  else delete document.documentElement.dataset.effects;
}
if (typeof window !== "undefined") {
  ipcRenderer.on("sdk:reduced-effects", (_event, reduced) => applyReducedEffects(reduced === true));
  window.addEventListener("DOMContentLoaded", () => {
    void ipcRenderer.invoke("sdk:reduced-effects").then((reduced) => {
      if (typeof reduced === "boolean") applyReducedEffects(reduced);
    });
  });
}

// Expose capabilities individually; the renderer never receives raw IPC or Node access.
contextBridge.exposeInMainWorld(
  "sdkDesktop",
  Object.freeze({
    getVersion: () => ipcRenderer.invoke("sdk:version"),
    backendEndpoint: () => ipcRenderer.invoke("sdk:backend-endpoint"),
    backendDiagnostics: () => ipcRenderer.invoke("sdk:backend-diagnostics"),
    openExternalUrl: (url) => ipcRenderer.invoke("sdk:open-external", url),
    openDockerDesktop: () => ipcRenderer.invoke("sdk:open-docker"),
    openLogFolder: () => ipcRenderer.invoke("sdk:open-log-folder"),
    openFolder: (folder) => ipcRenderer.invoke("sdk:open-folder", folder),
    diskEncryption: (workspace) => ipcRenderer.invoke("sdk:disk-encryption", workspace),
    backendMode: () => ipcRenderer.invoke("sdk:backend-mode"),
    ...wslCapabilities,
    relaunch: () => ipcRenderer.invoke("sdk:relaunch"),
    stopLegacyTraefik: () => ipcRenderer.invoke("sdk:stop-legacy-traefik"),
    uninstall: (deleteProjects) => ipcRenderer.invoke("sdk:uninstall", { deleteProjects: deleteProjects === true }),
    pickDirectory: (defaultPath) => ipcRenderer.invoke("sdk:pick-directory", defaultPath),
    notificationsSupported: () => ipcRenderer.invoke("sdk:notifications-supported"),
    notify: (title, body) => ipcRenderer.invoke("sdk:notify", { title, body }),
    rikaCredentials: () => ipcRenderer.invoke("sdk:rika-credentials"),
    saveRikaCredentials: (login, password) => ipcRenderer.invoke("sdk:save-rika-credentials", { login, password }),
    clearRikaCredentials: () => ipcRenderer.invoke("sdk:clear-rika-credentials"),
    gitlabStatus: () => ipcRenderer.invoke("sdk:gitlab-status"),
    gitlabCheck: () => ipcRenderer.invoke("sdk:gitlab-check"),
    gitlabConnect: (token) => ipcRenderer.invoke("sdk:gitlab-connect", token),
    gitlabDisconnect: () => ipcRenderer.invoke("sdk:gitlab-disconnect"),
    gitlabProjects: (search) => ipcRenderer.invoke("sdk:gitlab-projects", search),
    gitlabRefs: (projectId, search) => ipcRenderer.invoke("sdk:gitlab-refs", projectId, search),
    updateSupport: () => ipcRenderer.invoke("sdk:update-support"),
    downloadUpdate: (tag) => ipcRenderer.invoke("sdk:update-download", tag),
    installUpdate: () => ipcRenderer.invoke("sdk:update-install"),
    // Avancement du téléchargement. Seule la charge utile passe au rendu, jamais l'événement IPC.
    onUpdateProgress: (callback) => {
      const listener = (_event, progress) => callback(progress);
      ipcRenderer.on("sdk:update-progress", listener);
      return () => ipcRenderer.removeListener("sdk:update-progress", listener);
    },
  }),
);
