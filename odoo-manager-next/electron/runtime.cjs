const fs = require("node:fs");
const path = require("node:path");
const os = require("node:os");
const net = require("node:net");
const { spawn } = require("node:child_process");
const { randomBytes, randomUUID, createHash } = require("node:crypto");

const APP_ORIGIN = "app://sdk";
const API_TOKEN_HEADER = "X-SDK-Manager-Token";
const API_TOKEN_VARIABLE = "ODOO_MANAGER_API_TOKEN";
// Le backend s'arrête seul quand l'application disparaît sans l'arrêter (plantage, arrêt forcé) :
// il surveille ce processus, et la fermeture de son entrée standard, que l'application garde
// ouverte sans y écrire. Voir odoo_manager_core/parent_watch.py.
const PARENT_PID_VARIABLE = "ODOO_MANAGER_PARENT_PID";
const WATCH_STDIN_VARIABLE = "ODOO_MANAGER_WATCH_STDIN";
// Temps laissé au backend d'une session précédente pour arrêter Docker et libérer le port.
const LEFTOVER_STOP_MS = 5000;
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function configPath(env = process.env, platform = process.platform, home = os.homedir()) {
  const expand = (value) => value.replace(/^~(?=$|[\\/])/, home);
  if (env.ODOO_MANAGER_CONFIG) return expand(env.ODOO_MANAGER_CONFIG);
  if (env.ODOO_MANAGER_CONFIG_DIR) return path.join(expand(env.ODOO_MANAGER_CONFIG_DIR), "config.json");
  const directory =
    platform === "darwin"
      ? path.join(home, "Library/Application Support/Odoo Manager")
      : platform === "win32"
        ? path.join(env.APPDATA || path.join(home, "AppData/Roaming"), "Odoo Manager")
        : path.join(env.XDG_CONFIG_HOME || path.join(home, ".config"), "odoo-manager");
  return path.join(directory, "config.json");
}

function configuredPort(env = process.env) {
  try {
    const value = JSON.parse(fs.readFileSync(configPath(env), "utf8")).api_port;
    if (Number.isInteger(value) && value >= 1024 && value <= 65535) return value;
  } catch {
    /* First launch uses the established port. */
  }
  return 18765;
}

// Scripts et intégrateurs lisent le jeton de la session dans ce fichier, à côté de config.json.
function apiTokenPath(env = process.env) {
  return path.join(path.dirname(configPath(env)), "api-token");
}

// `wsl.exe` ne transmet à Linux que les variables Windows listées dans WSLENV. Passer le jeton
// ainsi, plutôt qu'en argument de la commande, le garde hors de la liste des processus.
function mergeWslenv(current, name) {
  const names = String(current || "")
    .split(":")
    .filter(Boolean);
  return names.some((entry) => entry.split("/")[0] === name) ? names.join(":") : [...names, name].join(":");
}

function reservePort(port) {
  return new Promise((resolve, reject) => {
    const server = net.createServer();
    server.once("error", reject);
    server.listen(port, "127.0.0.1", () => {
      const selected = server.address().port;
      server.close((error) => (error ? reject(error) : resolve(selected)));
    });
  });
}

/**
 * Réserve le port voulu, sinon un port libre au hasard.
 *
 * `reclaim(port)` peut libérer le port occupé avant le repli : il rend true quand le port est
 * de nouveau libre.
 */
async function selectPort(preferred, reclaim = null) {
  try {
    return await reservePort(preferred);
  } catch {
    if (reclaim && (await reclaim(preferred).catch(() => false))) {
      try {
        return await reservePort(preferred);
      } catch {
        /* Repris entre-temps par un autre programme. */
      }
    }
    return reservePort(0);
  }
}

function externalUrl(value) {
  if (typeof value !== "string" || value.length > 8192) throw new Error("URL invalide.");
  const url = new URL(value);
  if (!["https:", "http:"].includes(url.protocol) || url.username || url.password)
    throw new Error("URL non autorisée.");
  return url.href;
}

function staticPath(urlValue, root) {
  const url = new URL(urlValue);
  if (url.protocol !== "app:" || url.host !== "sdk") throw new Error("Origine non autorisée.");
  const relative = decodeURIComponent(url.pathname);
  if (relative.includes("\\") || relative.includes("\0")) throw new Error("Chemin invalide.");
  const target = path.resolve(root, "." + (relative === "/" ? "/index.html" : relative));
  if (!target.startsWith(path.resolve(root) + path.sep)) throw new Error("Chemin non autorisé.");
  return target;
}

function contentPolicy(html, endpoint) {
  // Next export emits bootstrap scripts. Authorize their exact bytes, never arbitrary inline JS.
  const hashes = [...html.matchAll(/<script\b[^>]*>([\s\S]*?)<\/script>/gi)]
    .filter((match) => match[1])
    .map((match) => "'sha256-" + createHash("sha256").update(match[1]).digest("base64") + "'");
  return `default-src 'self'; script-src 'self' ${hashes.join(" ")}; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self' ${endpoint}; object-src 'none'; base-uri 'none'; frame-src 'none'; frame-ancestors 'none'; form-action 'none'`;
}

class Backend {
  // `command` remplace executable/args quand le backend tourne ailleurs que sur
  // Windows : dans la distribution WSL, la commande dépend du port retenu.
  constructor({
    executable,
    args = [],
    logDir,
    env = process.env,
    command = null,
    preferredPort = null,
    beforeStart = null,
    onFallback = null,
  }) {
    this.executable = executable;
    this.args = args;
    this.command = command;
    this.beforeStart = beforeStart;
    // Repli sur `executable` quand `command` échoue : l'environnement Linux installé peut
    // cesser de démarrer, et le backend natif reste utilisable.
    this.onFallback = onFallback;
    this.preferredPort = preferredPort;
    this.logDir = logDir;
    this.logPath = path.join(logDir, "backend.log");
    this.env = env;
    this.instance = randomUUID();
    // Tiré à chaque lancement : toute requête au backend doit le présenter.
    this.apiToken = randomBytes(32).toString("base64url");
    this.tokenPath = apiTokenPath(env);
    this.child = null;
    this.ready = false;
  }

  log(message) {
    fs.appendFileSync(this.logPath, message + "\n");
  }

  authorized(init = {}) {
    return { ...init, headers: { ...init.headers, [API_TOKEN_HEADER]: this.apiToken } };
  }

  // Écrit par renommage, lisible par le seul utilisateur : un fichier à moitié écrit n'est jamais lu.
  writeTokenFile() {
    try {
      fs.mkdirSync(path.dirname(this.tokenPath), { recursive: true });
      const temporary = `${this.tokenPath}.${process.pid}.tmp`;
      fs.writeFileSync(temporary, this.apiToken, { mode: 0o600 });
      fs.renameSync(temporary, this.tokenPath);
    } catch (error) {
      this.log(`Fichier du jeton de l'API non écrit : ${error.message}`);
    }
  }

  removeTokenFile() {
    try {
      // Une autre instance a pu le réécrire depuis : on ne supprime que le sien.
      if (fs.readFileSync(this.tokenPath, "utf8") === this.apiToken) fs.rmSync(this.tokenPath, { force: true });
    } catch {
      /* Déjà absent. */
    }
  }

  // Réserve le port et ouvre le journal, sans lancer le backend. La politique de sécurité de la
  // fenêtre et le pont `backend-endpoint` n'ont besoin que de l'adresse : la fenêtre peut donc
  // s'afficher pendant que le backend démarre, au lieu de l'attendre.
  async reserve() {
    if (this.endpoint) return this.endpoint;
    fs.mkdirSync(this.logDir, { recursive: true });
    if (fs.existsSync(this.logPath) && fs.statSync(this.logPath).size > 2_000_000) {
      fs.rmSync(path.join(this.logDir, "backend.previous.log"), { force: true });
      fs.renameSync(this.logPath, path.join(this.logDir, "backend.previous.log"));
    }
    this.port = await selectPort(this.preferredPort || configuredPort(this.env), (port) => this.stopLeftover(port));
    this.endpoint = `http://127.0.0.1:${this.port}`;
    this.log(`\n=== SDK Local Manager Electron · ${new Date().toISOString()} · ${this.endpoint} ===`);
    return this.endpoint;
  }

  /**
   * Arrête le backend d'une session précédente resté sur le port habituel, et dit si le port est libre.
   *
   * Une application tuée (plantage, arrêt forcé) laissait son backend démarré : il gardait le
   * port, et chaque session suivante se rabattait sur un port au hasard. Seul un backend qui
   * accepte le jeton laissé sur disque par cette application est arrêté : un autre programme,
   * ou le backend du script de développement (jeton à part), n'est jamais touché. Le verrou
   * d'instance unique garantit qu'aucune autre fenêtre de l'application ne s'en sert.
   */
  async stopLeftover(port) {
    let token = "";
    try {
      token = fs.readFileSync(this.tokenPath, "utf8").trim();
    } catch {
      return false;
    }
    if (!token || token === this.apiToken) return false;
    const endpoint = `http://127.0.0.1:${port}`;
    const headers = { [API_TOKEN_HEADER]: token };
    try {
      const response = await fetch(endpoint + "/api/health", { headers, signal: AbortSignal.timeout(750) });
      const health = await response.json();
      if (!response.ok || !health.ok) return false;
      this.log(`Backend d'une session précédente encore actif sur le port ${port} (processus ${health.pid}) : arrêt.`);
      await fetch(endpoint + "/api/system/shutdown", {
        method: "POST",
        headers,
        signal: AbortSignal.timeout(1500),
      });
    } catch {
      return false;
    }
    const deadline = Date.now() + LEFTOVER_STOP_MS;
    while (Date.now() < deadline) {
      try {
        await reservePort(port);
        this.log(`Port ${port} libéré.`);
        return true;
      } catch {
        await sleep(100);
      }
    }
    this.log(`Port ${port} toujours occupé après l'arrêt de l'ancien backend.`);
    return false;
  }

  /**
   * Démarre le backend, et retombe sur l'exécutable natif si la commande dédiée échoue.
   *
   * Un poste dont la virtualisation vient d'être désactivée gardait une application inutilisable
   * alors que le backend Windows était installé à côté.
   */
  async start() {
    try {
      await this.launch();
    } catch (error) {
      if (!this.command || !this.onFallback) throw error;
      this.log(error.stack || error.message);
      this.command = null;
      this.beforeStart = null;
      this.error = null;
      this.onFallback(error);
      await this.launch();
    }
  }

  async launch() {
    await this.reserve();
    // Préparation de l'environnement du backend (distribution WSL) : la fenêtre, elle, est déjà affichée.
    if (this.beforeStart) await this.beforeStart();
    const fd = fs.openSync(this.logPath, "a");
    try {
      const target = this.command
        ? this.command(this.port, this.instance)
        : { executable: this.executable, args: this.args };
      this.child = spawn(target.executable, target.args, {
        env: {
          ...this.env,
          ODOO_GUI_HOST: "127.0.0.1",
          ODOO_GUI_PORT: String(this.port),
          ODOO_MANAGER_LOG_DIR: this.logDir,
          ODOO_MANAGER_INSTANCE_ID: this.instance,
          [API_TOKEN_VARIABLE]: this.apiToken,
          // Sans effet dans WSL, où ce numéro n'existe pas : là, seule l'entrée standard compte.
          [PARENT_PID_VARIABLE]: String(process.pid),
          [WATCH_STDIN_VARIABLE]: "1",
          ...(process.platform === "win32" ? { WSLENV: mergeWslenv(this.env.WSLENV, API_TOKEN_VARIABLE) } : {}),
        },
        windowsHide: true,
        // Tube jamais écrit : le système le ferme quand l'application disparaît, et le backend
        // s'arrête en lisant la fin de fichier.
        stdio: ["pipe", fd, fd],
      });
      // Tube fermé à l'arrêt du backend : rien à signaler.
      this.child.stdin.on("error", () => {});
      this.child.on("error", (error) => {
        this.error = error;
        this.log(error.message);
      });
    } finally {
      fs.closeSync(fd);
    }
    // Le backend répond en ~0,1 s : un pas fixe de 250 ms doublait ce délai. Le pas s'allonge
    // ensuite pour ne pas marteler un backend lent, à budget total inchangé.
    const deadline = Date.now() + 30_000;
    for (let step = 25; Date.now() < deadline; step = Math.min(step * 2, 250)) {
      if (this.error) throw this.error;
      if (this.child.exitCode !== null) throw new Error(`Le backend s’est arrêté (code ${this.child.exitCode}).`);
      try {
        const response = await fetch(
          this.endpoint + "/api/health",
          this.authorized({ signal: AbortSignal.timeout(500) }),
        );
        const health = await response.json();
        if (response.ok && health.ok && health.instance_id === this.instance) {
          this.ready = true;
          this.writeTokenFile();
          this.log("Backend opérationnel et identité vérifiée.");
          return;
        }
      } catch {
        /* Backend initialization may take several seconds. */
      }
      await sleep(step);
    }
    throw new Error("Le backend ne répond pas après le démarrage. Consultez le journal.");
  }

  diagnostics() {
    let details = "Journal indisponible.";
    try {
      details = fs.readFileSync(this.logPath, "utf8").slice(-16000);
    } catch {
      /* absent */
    }
    return { log_path: this.logPath, details };
  }

  async stop() {
    if (this.stopping) return this.stopping;
    this.stopping = this.terminate();
    return this.stopping;
  }

  async terminate() {
    const child = this.child;
    this.removeTokenFile();
    if (!child || child.exitCode !== null || this.error) return;
    // Never send shutdown to a different instance that acquired the port after a crash.
    try {
      const health = await (
        await fetch(this.endpoint + "/api/health", this.authorized({ signal: AbortSignal.timeout(750) }))
      ).json();
      if (health.instance_id === this.instance) {
        await fetch(
          this.endpoint + "/api/system/shutdown",
          this.authorized({ method: "POST", signal: AbortSignal.timeout(1500) }),
        );
      }
    } catch {
      /* The child may already be exiting. */
    }
    for (let i = 0; i < 40 && child.exitCode === null && child.signalCode === null; i++) await sleep(100);
    if (child.exitCode === null && child.signalCode === null) {
      if (process.platform === "win32") {
        await new Promise((resolve) => {
          const killer = spawn("taskkill", ["/PID", String(child.pid), "/T", "/F"], { windowsHide: true });
          killer.once("close", resolve);
          killer.once("error", resolve);
        });
      } else {
        child.kill("SIGTERM");
        for (let i = 0; i < 20 && child.exitCode === null && child.signalCode === null; i++) await sleep(100);
        if (child.exitCode === null && child.signalCode === null) child.kill("SIGKILL");
      }
    }
  }
}

/**
 * Vrai quand Chromium compose la fenêtre sans carte graphique (`disabled_software`, `unavailable_off`…) :
 * fréquent sous Linux (pilote écarté, machine virtuelle, Wayland). Animations et flou y coûtent du processeur.
 */
function reducedEffects(featureStatus) {
  return !String(featureStatus?.gpu_compositing || "").startsWith("enabled");
}

/**
 * Taille de fenêtre et zoom adaptés à la zone utile de l'écran (en points, mise à l'échelle du système déjà
 * appliquée) : sur 1920×1080 à 150 % (1280×680 utiles) ou 1366×768, l'interface pensée pour 1440×900 paraît
 * grossie et déborde. On réduit le zoom pour garder au moins 1280×760 de place, sans descendre sous 80 %
 * (lisibilité).
 */
function windowFit(workArea) {
  const zoom = Math.min(1, Math.max(0.8, Math.min(workArea.width / 1280, workArea.height / 760)));
  return {
    width: Math.min(1440, workArea.width),
    height: Math.min(900, workArea.height),
    zoom: Math.round(zoom * 100) / 100,
  };
}

module.exports = {
  APP_ORIGIN,
  reducedEffects,
  windowFit,
  API_TOKEN_HEADER,
  Backend,
  apiTokenPath,
  configPath,
  mergeWslenv,
  configuredPort,
  selectPort,
  externalUrl,
  staticPath,
  contentPolicy,
};
