import io
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import ANY, patch

from odoo_manager_core import database_restore, project_service
from odoo_manager_core.config import ManagerSettings
from odoo_manager_core.project_service import (
    COLLATION_MISMATCH_SQL,
    DATABASE_EXPIRATION_DAYS,
    ODOO_STARTUP_LOG,
    ODOO_STARTUP_STATUS,
    ODOO_STATE_MARKER,
    PGVECTOR_IMAGE_REQUIRED_MESSAGE,
    MissingPythonDependency,
    NeutralizationRestartError,
    OdooError,
    ProjectService,
    add_postgres_healthcheck_start_period,
    odoo_websocket_port,
    older_version_bound,
    remove_odoo_container_command,
    set_websocket_route_port,
    use_pgvector_postgres_image,
    websocket_route,
)
from odoo_manager_core.traefik import reset_traefik_entrypoint_cache

# Compose d'un projet où Odoo a été lancé comme commande du conteneur (ajout local au modèle).
ODOO_COMMAND_COMPOSE = (
    "services:\n"
    "  postgresql-DEMO:\n"
    "    image: postgres:16\n"
    "    # command: postgres\n"
    "  odoo-DEMO:\n"
    "    container_name: odoo-DEMO\n"
    "    tty: true\n"
    '    command: ["odoo", "-c", "/home/odoo/srv/conf/odoo.conf"]\n'
    "    stop_grace_period: 1s\n"
)
ODOO_AS_CONTAINER_COMMAND = "/bin/bash /usr/local/bin/odoo -c /home/odoo/srv/conf/odoo.conf"

# Étiquettes Traefik du modèle de projet : le websocket vise le port gevent.
WEBSOCKET_COMPOSE = (
    "services:\n"
    "  odoo-DEMO:\n"
    "    container_name: odoo-DEMO\n"
    "    labels:\n"
    "      - traefik.enable=true\n"
    "      - traefik.http.routers.odoo-DEMO.rule=Host(`dev.DEMO.localhost`)\n"
    "      - traefik.http.services.odoo-DEMO.loadbalancer.server.port=8069\n"
    "      # Odoo Websocket\n"
    "      - traefik.http.routers.odoo-DEMO-ws.rule=Path(`/websocket`) && Host(`dev.DEMO.localhost`)\n"
    "      - traefik.http.services.odoo-DEMO-ws.loadbalancer.server.port=8072\n"
    "      - traefik.http.routers.odoo-DEMO-ws.service=odoo-DEMO-ws@docker\n"
    "    networks:\n"
    "      - traefik-local\n"
)

TRAEFIK_MIDDLEWARE_LABELS = (
    "traefik.http.middlewares.odoo-forward.headers.customrequestheaders.X-Forwarded-Proto=http,"
    "traefik.http.middlewares.odoo-compress.compress=true,"
    "traefik.http.middlewares.odoo-headers.headers.hostsproxyheaders=websocket,Upgrade"
)


def has_command_tail(commands, tail):
    return any(command[-len(tail) :] == tail for command in commands)


def traefik_container(
    name="traefik",
    state="running",
    ports="127.0.0.1:80->80/tcp",
    networks="traefik-local",
    working_dir="",
    labels=TRAEFIK_MIDDLEWARE_LABELS,
    container_id=None,
):
    """Ligne `docker ps` d'un conteneur Traefik, telle que la lit la détection."""
    return "\t".join((container_id or f"id-{name}", name, "traefik:3.6", state, ports, networks, working_dir, labels))


class FakeRunner:
    def __init__(self):
        self.streams = []
        self.captures = []
        self.statuses = {}
        self.health_statuses = {}
        self.odoo_server_running = True
        # États successifs renvoyés par la sonde du serveur Odoo, puis `odoo_server_running`.
        self.odoo_states = []
        self.odoo_port_ready = True
        self.odoo_port_states = []
        self.odoo_init_commands = []
        self.stream_codes = []
        self.stream_output = []
        self.compose_up_output = []
        self.compose_container_ids = []
        self.localtime_mounts = {}
        self.container_networks = {}
        self.container_working_dirs = {}
        self.missing_networks = set()
        self.missing_network_outputs = {}
        self.networks_missing_after_stream = set()
        self.database_query_outputs = {}
        self.traefik_containers = []
        self.traefik_containers_after_up = None
        self.traefik_arguments = {}
        self.published_port_owners = {}
        self.absent_container_files = set()

    def stream(self, command, cwd=None, log=None):
        self.streams.append((list(command), Path(cwd) if cwd else None))
        if self.traefik_containers_after_up is not None and command[-2:] == ["up", "-d"]:
            self.traefik_containers = self.traefik_containers_after_up
        if log:
            log("$ " + " ".join(command))
            if self.stream_output and any("--stop-after-init" in argument for argument in command):
                for line in self.stream_output:
                    log(line)
            if "compose" in command and "up" in command:
                for line in self.compose_up_output:
                    log(line)
        code = self.stream_codes.pop(0) if self.stream_codes else 0
        self.missing_networks.update(self.networks_missing_after_stream)
        self.networks_missing_after_stream.clear()
        return code

    def capture(self, command, cwd=None, timeout=10):
        self.captures.append((list(command), Path(cwd) if cwd else None, timeout))
        command = list(command)
        if "psql" in command and "-Atc" in command:
            query = command[command.index("-Atc") + 1]
            for fragment, result in self.database_query_outputs.items():
                if fragment in query:
                    return 0, result
            if "SELECT name || '|' || state FROM ir_module_module WHERE name IN" in query:
                names = [name.strip().strip("'") for name in query.partition("IN (")[2].partition(")")[0].split(",")]
                return 0, "\n".join(f"{name}|installed" for name in names)
        if command[-3:] == ["compose", "ps", "-aq"]:
            output = "\n".join(self.compose_container_ids)
            return (0, output) if output else (0, "")
        if len(command) >= 5 and command[1:3] == ["inspect", "-f"] and "/etc/localtime" in command[3]:
            return 0, self.localtime_mounts.get(command[4], "")
        if len(command) >= 5 and command[1:3] == ["inspect", "-f"] and "project.working_dir" in command[3]:
            return 0, self.container_working_dirs.get(command[4], "")
        if len(command) >= 5 and command[1:3] == ["inspect", "-f"] and "NetworkSettings.Networks" in command[3]:
            networks = self.container_networks.get(command[4], {})
            output = "".join(f"{name}|{network_id};" for name, network_id in networks.items())
            return 0, output
        if len(command) >= 3 and command[-3:-1] == ["network", "inspect"]:
            network_id = command[-1]
            if network_id in self.missing_networks:
                return 1, self.missing_network_outputs.get(
                    network_id,
                    f"Error response from daemon: network {network_id} not found",
                )
            return 0, "[]"
        if len(command) >= 5 and command[1:4] == ["inspect", "-f", "{{.State.Status}}"]:
            status = self.statuses.get(command[4], "absent")
            return (0, status) if status != "absent" else (1, "")
        if len(command) >= 5 and command[1:3] == ["inspect", "-f"] and ".State.Health.Status" in command[3]:
            statuses = self.health_statuses.get(command[4], "none")
            if isinstance(statuses, list):
                status = statuses.pop(0) if len(statuses) > 1 else statuses[0]
            else:
                status = statuses
            return (0, status) if status != "absent" else (1, "")
        if len(command) >= 5 and command[1:3] == ["inspect", "-f"] and "json .State.Health" in command[3]:
            return 0, '{"Status":"unhealthy"}'
        if len(command) >= 4 and command[1:3] == ["logs", "--tail"]:
            if command[-1].startswith("odoo-"):
                return 0, "odoo container startup log"
            return 0, "database system is starting up"
        if len(command) >= 5 and command[1] == "exec" and ODOO_STATE_MARKER in command[-1]:
            if self.odoo_states:
                state = self.odoo_states.pop(0)
            else:
                state = "running" if self.odoo_server_running else "exited:1"
            return (124, "") if state == "unknown" else (0, ODOO_STATE_MARKER + state)
        if len(command) >= 5 and command[1] == "exec" and "then echo present" in command[-1]:
            absent = any(path in command[-1] for path in self.absent_container_files)
            return 0, "absent" if absent else "present"
        if len(command) >= 5 and command[1:3] == ["exec", "odoo-DEMO"] and command[3:5] == ["sh", "-lc"]:
            if "/proc/1/cmdline" in command[-1]:
                init_command = self.odoo_init_commands.pop(0) if self.odoo_init_commands else "/bin/bash"
                return 0, init_command
            if ODOO_STARTUP_STATUS in command[-1]:
                return 0, "1"
            if ODOO_STARTUP_LOG in command[-1]:
                return 0, "ModuleNotFoundError: No module named 'missing_dependency'"
            if "tail -n 120" in command[-1]:
                return 0, "odoo startup traceback"
            if "tail -n 30" in command[-1]:
                return 0, "42 python3 /home/odoo/srv/server/odoo/odoo-bin"
            return (0, "") if self.odoo_server_running else (1, "")
        if len(command) >= 5 and command[1:3] == ["exec", "odoo-DEMO"] and command[3:5] == ["python3", "-c"]:
            if self.odoo_port_states:
                ready = self.odoo_port_states.pop(0)
            else:
                ready = self.odoo_port_ready
            return (0, "") if ready else (1, "")
        if len(command) >= 3 and command[1:3] == ["port", "odoo-DEMO"]:
            return 1, ""
        if command[1:5] == ["ps", "-a", "--no-trunc", "--format"]:
            return 0, "\n".join(self.traefik_containers)
        if command[1:5] == ["ps", "--no-trunc", "--format", "{{.Labels}}"]:
            return 0, "\n".join(line.split("\t", 7)[-1] for line in self.traefik_containers if "\trunning\t" in line)
        if command[1:3] == ["ps", "--filter"]:
            return 0, self.published_port_owners.get(command[3].split("=", 1)[-1], "")
        if len(command) >= 5 and command[1:3] == ["inspect", "-f"] and "json .Args" in command[3]:
            return 0, self.traefik_arguments.get(command[4], '["--entrypoints.web.address=:80"]\t[]')
        return 0, ""


class WebsocketRouteTests(unittest.TestCase):
    def test_websocket_port_follows_the_odoo_server_mode(self):
        self.assertEqual(8069, odoo_websocket_port("[options]\nhttp_port = 8069\ngevent_port = 8072\n# workers = 2\n"))
        self.assertEqual(8072, odoo_websocket_port("[options]\nworkers = 2\n"))
        self.assertEqual(9000, odoo_websocket_port("[options]\nworkers = 4\ngevent_port = 9000\n"))
        self.assertEqual(8073, odoo_websocket_port("[options]\nworkers = 2\nlongpolling_port = 8073\n"))
        self.assertEqual(8070, odoo_websocket_port("[options]\nworkers = 0\nhttp_port = 8070\n"))
        self.assertEqual(8069, odoo_websocket_port(""))

    def test_only_the_websocket_service_port_changes(self):
        self.assertEqual(("odoo-DEMO-ws", 8072, 9, "odoo-DEMO"), websocket_route(WEBSOCKET_COMPOSE))

        updated = set_websocket_route_port(WEBSOCKET_COMPOSE, 8069)

        self.assertEqual(
            WEBSOCKET_COMPOSE.replace(
                "odoo-DEMO-ws.loadbalancer.server.port=8072", "odoo-DEMO-ws.loadbalancer.server.port=8069"
            ),
            updated,
        )
        self.assertIn("odoo-DEMO.loadbalancer.server.port=8069", updated)
        self.assertIsNone(websocket_route("services:\n  odoo-DEMO:\n    image: odoo\n"))


class ProjectServiceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.project_path = self.root / "DEMO"
        self.project_path.mkdir()
        (self.project_path / "compose.yml").write_text("services: {}\n", encoding="utf-8")
        self.settings = ManagerSettings.from_dict({}, str(self.root))
        self.runner = FakeRunner()
        self.service = ProjectService(self.settings, self.root, runner=self.runner)
        reset_traefik_entrypoint_cache()

    def tearDown(self):
        self.temporary.cleanup()

    def test_start_project_reuses_existing_containers_without_recreate(self):
        self.runner.statuses = {
            "odoo-DEMO": "running",
            "postgresql-DEMO": "running",
        }

        self.service.start_project("DEMO", log=lambda _line: None)

        commands = [command for command, _cwd in self.runner.streams]
        self.assertTrue(has_command_tail(commands, ["compose", "up", "-d", "--no-recreate"]))

    @patch("odoo_manager_core.project_service.platform.system", return_value="Darwin")
    def test_macos_postgres_first_bootstrap_is_retried_and_restores_odoo_role(self, _platform):
        (self.project_path / "odoo.conf").write_text("db_user = odoo\ndb_password = odoo\n", encoding="utf-8")
        self.runner.statuses["postgresql-DEMO"] = "exited"
        self.runner.health_statuses["postgresql-DEMO"] = "healthy"
        self.runner.captures = []
        original_capture = self.runner.capture

        def capture(command, cwd=None, timeout=10):
            if command[-1] == "postgresql-DEMO" and "logs" in command:
                return 0, 'FATAL: data directory "/var/lib/postgresql/data" has wrong ownership'
            return original_capture(command, cwd, timeout)

        self.runner.capture = capture
        with (
            patch.object(self.service, "container_status", return_value="exited"),
            patch.object(self.service, "wait_for_postgres") as wait_for_postgres,
        ):
            result = self.service.recover_macos_postgres_bootstrap("DEMO", self.project_path, log=lambda _line: None)

        self.assertEqual(result, 0)
        wait_for_postgres.assert_called_once_with("DEMO", log=ANY)
        commands = [command for command, _cwd in self.runner.streams]
        self.assertTrue(has_command_tail(commands, ["compose", "up", "-d", "--no-recreate"]))
        captures = [command for command, _cwd, _timeout in self.runner.captures]
        self.assertTrue(
            any('CREATE ROLE "odoo"' in command[-1] for command in captures if command and "psql" in command)
        )
        self.assertFalse(has_command_tail(commands, ["compose", "up", "--pull", "always", "-d"]))

    def test_start_project_creates_missing_containers_without_forced_pull(self):
        self.runner.statuses = {
            "odoo-DEMO": "absent",
            "postgresql-DEMO": "absent",
        }

        self.service.compose_up_project("DEMO", self.project_path, log=lambda _line: None)

        commands = [command for command, _cwd in self.runner.streams]
        self.assertTrue(has_command_tail(commands, ["compose", "up", "-d", "--no-recreate"]))
        self.assertFalse(any("--pull" in command for command in commands))

    @patch("odoo_manager_core.project_service.time.sleep", return_value=None)
    def test_start_project_waits_for_slow_postgres_then_resumes_compose(self, _sleep):
        self.runner.stream_codes = [1, 0]
        self.runner.statuses = {
            "postgresql-DEMO": "running",
            "odoo-DEMO": "running",
        }
        self.runner.health_statuses = {
            "postgresql-DEMO": ["unhealthy", "starting", "starting", "healthy"],
        }
        logs = []

        self.service.start_project("DEMO", log=logs.append)

        commands = [command for command, _cwd in self.runner.streams]
        compose_starts = [command for command in commands if command[-4:] == ["compose", "up", "-d", "--no-recreate"]]
        self.assertEqual(len(compose_starts), 2)
        self.assertTrue(any("encore en phase de démarrage" in line for line in logs))
        self.assertTrue(any("Reprise du démarrage Odoo" in line for line in logs))

    def test_start_project_waits_until_traefik_stops_returning_bad_gateway(self):
        statuses = iter((502, 502, 303))
        service = ProjectService(
            self.settings,
            self.root,
            runner=self.runner,
            http_probe=lambda _url: next(statuses),
        )
        logs = []

        service.wait_project_http("DEMO", log=logs.append, sleep=lambda _seconds: None)

        self.assertTrue(any("HTTP 502" in line for line in logs))
        self.assertTrue(any("HTTP 303" in line for line in logs))

    @patch("odoo_manager_core.project_service.http.client.HTTPConnection")
    def test_http_probe_distinguishes_refused_port_from_slow_response(self, connection_class):
        connection_class.return_value.request.side_effect = ConnectionRefusedError()
        self.assertEqual((0, "refused"), ProjectService.http_probe_result("http://dev.demo.localhost/web/login"))

        connection_class.return_value.request.side_effect = TimeoutError()
        self.assertEqual((0, "timeout"), ProjectService.http_probe_result("http://dev.demo.localhost/web/login"))

    @patch("odoo_manager_core.project_service.http.client.HTTPConnection")
    def test_http_probe_tells_traefik_404_from_another_web_server(self, connection_class):
        response = connection_class.return_value.getresponse.return_value
        response.status = 404
        for server, expected in (("", ""), ("Werkzeug/3.1.6 Python/3.12", ""), ("Microsoft-HTTPAPI/2.0", "foreign")):
            with self.subTest(server=server):
                response.getheader.return_value = server
                self.assertEqual(
                    (404, expected), ProjectService.http_probe_result("http://dev.demo.localhost/web/login")
                )

    def test_other_web_server_on_traefik_port_moves_traefik_to_a_free_port(self):
        service, traefik = self.make_busy_port_service({80})
        self.runner.statuses = {"traefik": "running"}
        self.runner.traefik_containers = [traefik_container(ports="0.0.0.0:80->80/tcp", working_dir=str(traefik))]
        self.runner.traefik_containers_after_up = [
            traefik_container(ports="127.0.0.1:8080->80/tcp", working_dir=str(traefik))
        ]
        stream = self.runner.stream

        def stream_with_stop(command, cwd=None, log=None):
            if command[-2:] == ["stop", "traefik"]:
                self.runner.traefik_containers = [traefik_container(state="exited", ports="", working_dir=str(traefik))]
            return stream(command, cwd=cwd, log=log)

        self.runner.stream = stream_with_stop
        urls = []

        def probe(url):
            urls.append(url)
            return (303, "") if ":8080/" in url else (404, "foreign")

        service.http_probe = probe
        logs = []
        service.wait_project_http("DEMO", log=logs.append, sleep=lambda _seconds: None)

        self.assertEqual("http://dev.DEMO.localhost:8080/web/login", urls[-1])
        self.assertTrue(any("Traefik utilise le port 8080 à la place" in line for line in logs))

    def test_other_web_server_on_port_is_named_when_traefik_cannot_move(self):
        service = ProjectService(self.settings, self.root, runner=self.runner, http_probe=lambda _url: (404, "foreign"))

        with self.assertRaises(RuntimeError) as raised:
            service.wait_project_http("DEMO", log=lambda _line: None, sleep=lambda _seconds: None)

        self.assertIn("Un autre programme que Traefik répond sur le port 80", str(raised.exception))

    def test_traefik_failures_name_the_real_cause(self):
        self.runner.traefik_containers = [traefik_container()]
        cases = (
            ((0, "refused"), ["port 80", "Odoo, lui, fonctionne"]),
            ((404, ""), ["ne connaît pas la route", "réseau traefik-local"]),
            ((502, ""), ["n'arrive pas à joindre odoo-DEMO:8069"]),
            ((0, "timeout"), ["dépassent le délai"]),
        )
        for probe_result, expected in cases:
            with self.subTest(probe_result=probe_result):
                service = ProjectService(
                    self.settings, self.root, runner=self.runner, http_probe=lambda _url, result=probe_result: result
                )
                with self.assertRaises(RuntimeError) as raised:
                    service.wait_project_http("DEMO", max_wait=4, log=lambda _line: None, sleep=lambda _seconds: None)
                for fragment in expected:
                    self.assertIn(fragment, str(raised.exception))
                self.assertNotIn("Traefik ne fournit pas encore", str(raised.exception))

    def test_postgres_healthcheck_gets_start_period_once_with_backup(self):
        compose = self.project_path / "compose.yml"
        compose.write_text(
            "services:\n"
            "  postgresql-DEMO:\n"
            "    healthcheck:\n"
            '      test: ["CMD-SHELL", "pg_isready -U postgres"]\n'
            "      interval: 3s\n"
            "      retries: 5\n"
            "    environment:\n"
            "      - POSTGRES_PASSWORD=postgres\n"
            "  odoo-DEMO:\n"
            "    healthcheck:\n"
            '      test: ["CMD", "curl", "-f", "http://localhost:8069"]\n',
            encoding="utf-8",
        )
        logs = []

        self.service.fix_postgres_healthcheck_start_period(compose, log=logs.append)
        self.service.fix_postgres_healthcheck_start_period(compose, log=logs.append)

        content = compose.read_text(encoding="utf-8")
        self.assertEqual(1, content.count("start_period: 120s"))
        self.assertIn("      retries: 5\n      start_period: 120s\n    environment:", content)
        self.assertEqual(1, len(list(self.project_path.glob("compose.yml.healthcheck.bak.*"))))
        self.assertEqual(1, sum("start_period" in line for line in logs))

    def test_postgres_healthcheck_patch_keeps_existing_start_period_and_crlf(self):
        existing = "  db:\n    healthcheck:\n      test: pg_isready\n      start_period: 30s\n"
        self.assertEqual((existing, False), add_postgres_healthcheck_start_period(existing))

        windows = "  db:\r\n    healthcheck:\r\n      test: pg_isready\r\n      retries: 5\r\n"
        updated, changed = add_postgres_healthcheck_start_period(windows)
        self.assertTrue(changed)
        self.assertTrue(updated.endswith("      retries: 5\r\n      start_period: 120s\r\n"))

    def test_broken_docker_port_forwarding_is_repaired_by_restarting_traefik(self):
        self.runner.statuses = {"traefik": "running"}
        results = iter([(0, "reset"), (0, "reset"), (0, "reset"), (0, "reset"), (404, ""), (303, "")])
        service = ProjectService(self.settings, self.root, runner=self.runner, http_probe=lambda _url: next(results))
        logs = []

        service.wait_project_http("DEMO", log=logs.append, sleep=lambda _seconds: None)

        commands = [command for command, _cwd in self.runner.streams]
        self.assertEqual(1, sum(command[-2:] == ["restart", "traefik"] for command in commands))
        self.assertTrue(any("Redirection du port 80 rétablie" in line for line in logs))

    def test_traefik_is_not_restarted_when_port_answers(self):
        self.runner.statuses = {"traefik": "running"}
        service = ProjectService(self.settings, self.root, runner=self.runner, http_probe=lambda _url: (404, ""))

        self.assertTrue(service.ensure_traefik_port_reachable(log=lambda _line: None, sleep=lambda _seconds: None))
        self.assertFalse(any("restart" in command for command, _cwd in self.runner.streams))

    def test_freshly_started_traefik_gets_time_to_listen_before_any_restart(self):
        self.runner.statuses = {"traefik": "running"}
        results = iter([(0, "reset"), (0, "refused"), (404, "")])
        service = ProjectService(self.settings, self.root, runner=self.runner, http_probe=lambda _url: next(results))

        self.assertTrue(service.ensure_traefik_port_reachable(log=lambda _line: None, sleep=lambda _s: None, grace=5))
        self.assertFalse(any("restart" in command for command, _cwd in self.runner.streams))

    def test_traefik_blind_to_a_correct_project_is_restarted_once(self):
        # Traefik 3.6 : son fournisseur Docker peut cesser de suivre les démarrages sans rien journaliser.
        restarted = []
        results = iter([(404, "")] * 12 + [(303, "")] * 5)

        def probe(_url):
            return next(results) if not restarted else (303, "")

        self.runner.statuses = {"traefik": "running"}
        original_stream = self.runner.stream

        def stream(command, cwd=None, log=None):
            if command[-2:] == ["restart", "traefik"]:
                restarted.append(command)
            return original_stream(command, cwd, log)

        self.runner.stream = stream
        service = ProjectService(self.settings, self.root, runner=self.runner, http_probe=probe)
        logs = []
        with (
            patch.object(service, "traefik_route_problems", return_value=[]),
            patch.object(service, "traefik_container_name", return_value="traefik"),
        ):
            service.wait_project_http("DEMO", log=logs.append, sleep=lambda _seconds: None)

        self.assertEqual(1, len(restarted))
        self.assertTrue(any("redémarrage de traefik" in line for line in logs))

    def test_odoo_http_readiness_waits_for_first_page_instead_of_open_port(self):
        answers = iter([(2, "sans réponse : TimeoutError"), (1, "HTTP 500"), (0, "HTTP 303")])
        calls = []
        original_capture = self.runner.capture

        def capture(command, cwd=None, timeout=10):
            if "python3" in command and "/web/login" in command[-2]:
                calls.append(timeout)
                return next(answers)
            return original_capture(command, cwd, timeout)

        self.runner.capture = capture
        logs = []
        self.service.wait_odoo_http("odoo-DEMO", log=logs.append, sleep=lambda _seconds: None)

        self.assertEqual([60, 60, 60], calls)
        self.assertTrue(any("TimeoutError" in line for line in logs))
        self.assertTrue(any("Odoo répond dans son conteneur" in line for line in logs))

    def test_odoo_http_readiness_stops_when_process_dies(self):
        self.runner.odoo_server_running = False
        original_capture = self.runner.capture
        self.runner.capture = lambda command, cwd=None, timeout=10: (
            (2, "sans réponse : ConnectionRefusedError")
            if "python3" in command and "/web/login" in command[-2]
            else original_capture(command, cwd, timeout)
        )

        with self.assertRaisesRegex(RuntimeError, r"arrêté \(code 1\) pendant son chargement\. .*missing_dependency"):
            self.service.wait_odoo_http("odoo-DEMO", log=lambda _line: None, sleep=lambda _seconds: None)

    def test_wait_odoo_port_allows_slow_running_process(self):
        self.runner.odoo_port_states = [False, False, False, True]
        logs = []

        self.service.wait_odoo_port(
            "odoo-DEMO",
            max_wait=20,
            log=logs.append,
            sleep=lambda _seconds: None,
        )

        self.assertFalse(any("Derniers logs Odoo" in line for line in logs))

    def test_waits_for_image_entrypoint_before_starting_odoo(self):
        self.runner.statuses = {"odoo-DEMO": "running"}
        self.runner.odoo_init_commands = [
            "/bin/bash /init.sh /bin/bash",
            "/bin/bash /init.sh /bin/bash",
            "/bin/bash",
        ]
        logs = []

        self.service.wait_for_odoo_container_initialization(
            "odoo-DEMO",
            max_wait=20,
            log=logs.append,
            sleep=lambda _seconds: None,
        )

        self.assertTrue(any("installation des dépendances" in line for line in logs))
        self.assertIn("Préparation du conteneur Odoo terminée.", logs)

    def test_start_project_checks_image_entrypoint_before_odoo_process(self):
        self.runner.statuses = {
            "odoo-DEMO": "running",
            "postgresql-DEMO": "running",
        }
        self.runner.odoo_init_commands = ["/bin/bash /init.sh /bin/bash", "/bin/bash"]

        self.service.start_project("DEMO", log=lambda _line: None)

        init_probe_index = next(
            index
            for index, (command, _cwd, _timeout) in enumerate(self.runner.captures)
            if "/proc/1/cmdline" in command[-1]
        )
        process_probe_index = next(
            index
            for index, (command, _cwd, _timeout) in enumerate(self.runner.captures)
            if ODOO_STATE_MARKER in command[-1]
        )
        self.assertLess(init_probe_index, process_probe_index)

    def test_wait_odoo_port_stops_early_and_reports_logs_when_process_exits(self):
        self.runner.odoo_port_ready = False
        self.runner.odoo_server_running = False
        logs = []

        with self.assertRaisesRegex(RuntimeError, "processus Odoo s'est arrêté"):
            self.service.wait_odoo_port(
                "odoo-DEMO",
                max_wait=300,
                log=logs.append,
                sleep=lambda _seconds: None,
            )

        self.assertIn("odoo startup traceback", logs)
        self.assertIn("odoo container startup log", logs)
        self.assertIn("1", logs)
        self.assertIn("ModuleNotFoundError: No module named 'missing_dependency'", logs)

    def odoo_launches(self):
        return [
            command
            for command, _cwd in self.runner.streams
            if command[1:3] == ["exec", "-e"] and "LOG_ATTACHMENTS=False" in command
        ]

    def test_server_wrongly_seen_as_running_is_launched_instead_of_reported_stopped(self):
        # PROTEX_V17 : « Serveur Odoo déjà démarré », puis « arrêté avant d'ouvrir le port 8069 »
        # alors qu'aucun serveur n'avait jamais été lancé.
        self.runner.odoo_states = ["running", "exited:1", "running"]
        self.runner.odoo_port_states = [False, False, False, False, True]
        logs = []

        self.service.start_odoo_server("DEMO", log=logs.append, sleep=lambda _seconds: None)

        self.assertIn("Serveur Odoo déjà démarré dans odoo-DEMO", logs)
        self.assertIn("Aucun serveur Odoo actif dans odoo-DEMO : lancement du serveur...", logs)
        self.assertEqual(1, len(self.odoo_launches()))

    def test_slow_docker_does_not_turn_a_starting_server_into_a_stopped_one(self):
        self.runner.odoo_states = ["exited:0", "unknown", "unknown", "unknown", "running"]
        self.runner.odoo_port_states = [False, False, False, False, False, True]

        self.service.start_odoo_server("DEMO", log=lambda _line: None, sleep=lambda _seconds: None)

        self.assertEqual(1, len(self.odoo_launches()))

    def test_unknown_state_is_retried_before_launching_a_server(self):
        self.runner.odoo_states = ["unknown", "unknown", "running"]

        self.service.start_odoo_server("DEMO", log=lambda _line: None, sleep=lambda _seconds: None)

        self.assertEqual([], self.odoo_launches())

    def test_launched_server_without_exit_code_gets_a_grace_period(self):
        self.runner.odoo_port_ready = False
        self.runner.odoo_states = ["absent"] * 20
        port_checks = []
        original_capture = self.runner.capture

        def capture(command, cwd=None, timeout=10):
            if command[3:5] == ["python3", "-c"]:
                port_checks.append(command)
            return original_capture(command, cwd, timeout)

        self.runner.capture = capture

        with self.assertRaisesRegex(RuntimeError, "s'est arrêté avant d'ouvrir le port 8069"):
            self.service.wait_odoo_port("odoo-DEMO", log=lambda _line: None, sleep=lambda _seconds: None)

        # Vérification à 4 s, puis 10 s de grâce par pas de 2 s.
        self.assertEqual(8, len(port_checks))

    def test_stopped_server_reports_the_error_of_the_current_run_only(self):
        self.runner.odoo_port_ready = False
        self.runner.odoo_states = ["exited:255"]
        odoo_log = "\n".join(
            (
                "2026-09-15 19:41:21,556 379 ERROR PROTEX odoo.http: Exception during request handling.",
                "FileNotFoundError: [Errno 2] No such file or directory: '/home/odoo/srv/data/filestore/old'",
                "2026-09-17 14:17:31,000 90 INFO ? odoo: Odoo version 17.0",
                "2026-09-17 14:17:33,000 90 CRITICAL PROTEX odoo.service.server: Failed to initialize database `PROTEX`.",
                'psycopg2.OperationalError: connection to server at "postgresql-DEMO" failed',
            )
        )
        original_capture = self.runner.capture
        self.runner.capture = lambda command, cwd=None, timeout=10: (
            (0, odoo_log) if "tail -n 120" in command[-1] else original_capture(command, cwd, timeout)
        )

        with self.assertRaises(RuntimeError) as raised:
            self.service.wait_odoo_port("odoo-DEMO", log=lambda _line: None, sleep=lambda _seconds: None)

        message = str(raised.exception)
        self.assertIn("(code 255)", message)
        self.assertIn("psycopg2.OperationalError", message)
        self.assertNotIn("FileNotFoundError", message)

    def test_module_command_stops_server_even_when_docker_is_slow_to_answer(self):
        self.runner.odoo_states = ["unknown", "exited:0"]

        self.service.stop_odoo_server("DEMO", log=lambda _line: None, sleep=lambda _seconds: None)

        self.assertTrue(any("pkill" in command[-1] for command, _cwd in self.runner.streams))

    def test_odoo_container_command_is_removed_only_when_it_launches_odoo(self):
        updated, service = remove_odoo_container_command(ODOO_COMMAND_COMPOSE, "odoo-DEMO")

        self.assertEqual("odoo-DEMO", service)
        self.assertEqual(
            ODOO_COMMAND_COMPOSE.replace('    command: ["odoo", "-c", "/home/odoo/srv/conf/odoo.conf"]\n', ""), updated
        )
        self.assertEqual((updated, ""), remove_odoo_container_command(updated, "odoo-DEMO"))

        block_list = (
            "services:\n  odoo:\n    container_name: odoo-DEMO\n    command:\n      - odoo-bin\n    tty: true\n"
        )
        self.assertEqual(
            ("services:\n  odoo:\n    container_name: odoo-DEMO\n    tty: true\n", "odoo"),
            remove_odoo_container_command(block_list, "odoo-DEMO"),
        )
        for kept in (
            "services:\n  odoo-DEMO:\n    command: sleep infinity\n",
            "services:\n  web:\n    command: odoo\n  odoo-DEMO:\n    tty: true\n",
        ):
            self.assertEqual((kept, ""), remove_odoo_container_command(kept, "odoo-DEMO"))

    def test_stopping_odoo_run_by_the_container_recreates_it_instead_of_killing_it(self):
        compose = self.project_path / "compose.yml"
        compose.write_text(ODOO_COMMAND_COMPOSE, encoding="utf-8")
        self.runner.statuses["odoo-DEMO"] = "running"
        self.runner.odoo_init_commands = [ODOO_AS_CONTAINER_COMMAND]

        self.service.stop_odoo_server("DEMO", log=lambda _line: None, sleep=lambda _seconds: None)

        commands = [command for command, _cwd in self.runner.streams]
        self.assertFalse(any("pkill" in command[-1] for command in commands))
        self.assertTrue(has_command_tail(commands, ["compose", "up", "-d", "--no-deps", "odoo-DEMO"]))
        self.assertNotIn("command:", compose.read_text(encoding="utf-8").split("odoo-DEMO:", 1)[1])
        self.assertEqual(1, len(list(self.project_path.glob("compose.yml.command.bak.*"))))

    def test_stopping_odoo_run_by_the_container_fails_clearly_when_compose_cannot_change(self):
        self.runner.odoo_init_commands = [ODOO_AS_CONTAINER_COMMAND, ODOO_AS_CONTAINER_COMMAND]

        with self.assertRaisesRegex(RuntimeError, "lancé par le conteneur du projet lui-même"):
            self.service.stop_odoo_server("DEMO", log=lambda _line: None, sleep=lambda _seconds: None)

        self.assertFalse(any("pkill" in command[-1] for command, _cwd in self.runner.streams))

    def test_start_project_recreates_odoo_container_launched_by_compose_command(self):
        (self.project_path / "compose.yml").write_text(ODOO_COMMAND_COMPOSE, encoding="utf-8")
        self.runner.statuses = {"odoo-DEMO": "running", "postgresql-DEMO": "running"}

        self.service.start_project("DEMO", log=lambda _line: None)

        project_commands = [command[-4:] for command, cwd in self.runner.streams if cwd == self.project_path]
        self.assertEqual(
            [["compose", "up", "-d", "--no-recreate"], ["up", "-d", "--no-deps", "odoo-DEMO"]], project_commands[:2]
        )
        self.assertNotIn('command: ["odoo"', (self.project_path / "compose.yml").read_text(encoding="utf-8"))

    def test_view_parse_error_reason_includes_odoo_explanation(self):
        lines = [
            "2026-09-17 14:10:52,608 402 ERROR sudokeys_17092016 odoo.registry: Failed to load registry",
            "Traceback (most recent call last):",
            '  File "/home/odoo/srv/server/odoo/odoo/tools/convert.py", line 700, in _tag_root',
            "odoo.tools.convert.ParseError: while parsing /home/odoo/srv/server/addons/demo/views/res_config_settings_views.xml:3",
            "Erreur lors de la validation de la vue :",
            '<form string="Settings" class="oe_form_configuration" js_class="base_settings">',
            "Le champ `payslip_generate_and_send_trigger` n'existe pas",
            "View error context:",
            "{'name': 'res.config.settings.view.form.tracking'}",
        ]

        reason = ProjectService.odoo_command_failure_reason(lines)

        self.assertTrue(
            reason.endswith(
                "res_config_settings_views.xml:3 - Le champ `payslip_generate_and_send_trigger` n'existe pas"
            )
        )

    def test_cancelled_start_stops_only_containers_that_were_stopped_before(self):
        from odoo_manager_core import jobs

        for statuses, expected_stop in (
            ({"odoo-DEMO": "exited", "postgresql-DEMO": "running"}, True),
            ({"odoo-DEMO": "running", "postgresql-DEMO": "running"}, False),
        ):
            with self.subTest(statuses=statuses):
                self.runner.streams.clear()
                self.runner.statuses = dict(statuses)
                control = jobs.JobControl()
                with jobs.bind_control(control):
                    self.service.register_start_revert("DEMO", self.project_path, log=lambda _line: None)
                    control.run_reverts(lambda _line: None)
                commands = [command for command, _cwd in self.runner.streams]
                self.assertEqual(expected_stop, has_command_tail(commands, ["compose", "stop"]))

    def test_cancelled_module_operation_resets_only_the_pending_states_it_created(self):
        from odoo_manager_core import jobs

        self.runner.statuses = {"odoo-DEMO": "running", "postgresql-DEMO": "running"}
        self.runner.database_query_outputs = {
            "select name from ir_module_module where state in": "old_pending",
            "update ir_module_module": "sale -> installed",
        }
        queries = []
        original_capture = self.runner.capture

        def capture(command, cwd=None, timeout=10):
            if "psql" in command and "-Atc" in command:
                queries.append(command[command.index("-Atc") + 1])
            return original_capture(command, cwd, timeout)

        self.runner.capture = capture
        logs = []
        control = jobs.JobControl()
        with jobs.bind_control(control):
            self.service.register_module_operations_revert("DEMO", "demo", log=logs.append)
            control.run_reverts(logs.append)

        reset = next(query for query in queries if query.startswith("update ir_module_module"))
        self.assertIn("name not in ('old_pending')", reset)
        self.assertIn("when state = 'to install' then 'uninstalled' else 'installed'", reset)
        self.assertIn("Modules remis dans leur état précédent : sale -> installed", logs)

    def label_capture(self, port):
        original_capture = self.runner.capture

        def capture(command, cwd=None, timeout=10):
            if command[1:3] == ["inspect", "-f"] and "Config.Labels" in command[3]:
                self.runner.captures.append((list(command), cwd, timeout))
                return 0, port
            return original_capture(command, cwd, timeout)

        self.runner.capture = capture

    def test_websocket_route_is_moved_to_the_http_port_without_workers(self):
        # Constaté sur tous les projets : route vers 8072, workers commenté, websocket en 502.
        compose = self.project_path / "compose.yml"
        compose.write_text(WEBSOCKET_COMPOSE, encoding="utf-8")
        (self.project_path / "odoo.conf").write_text("[options]\ngevent_port = 8072\n# workers = 2\n", encoding="utf-8")
        self.label_capture("8072\n")
        logs = []

        self.assertTrue(self.service.align_websocket_route("DEMO", log=logs.append))

        self.assertIn("odoo-DEMO-ws.loadbalancer.server.port=8069", compose.read_text(encoding="utf-8"))
        self.assertEqual(1, len(list(self.project_path.glob("compose.yml.websocket.bak.*"))))
        self.assertTrue(any("vise désormais le port 8069" in line for line in logs))
        self.assertEqual(
            [["compose", "up", "-d", "--no-deps", "odoo-DEMO"]],
            [command[1:] for command, _cwd in self.runner.streams],
        )

    def test_websocket_route_already_aligned_changes_nothing(self):
        for conf, port in (("# workers = 2\n", "8069"), ("workers = 2\n", "8072")):
            with self.subTest(conf=conf):
                self.runner.streams.clear()
                compose = self.project_path / "compose.yml"
                compose.write_text(set_websocket_route_port(WEBSOCKET_COMPOSE, int(port)), encoding="utf-8")
                (self.project_path / "odoo.conf").write_text(f"[options]\n{conf}", encoding="utf-8")
                self.label_capture(port)

                self.assertFalse(self.service.align_websocket_route("DEMO", log=lambda _line: None))
                self.assertFalse(self.runner.streams)
                self.assertFalse(list(self.project_path.glob("compose.yml.websocket.bak.*")))

    def test_start_aligns_websocket_route_before_compose_creates_the_container(self):
        compose = self.project_path / "compose.yml"
        compose.write_text(WEBSOCKET_COMPOSE, encoding="utf-8")
        stream = self.runner.stream

        def check_compose(command, cwd=None, log=None):
            if command[-4:] == ["compose", "up", "-d", "--no-recreate"]:
                self.assertIn("odoo-DEMO-ws.loadbalancer.server.port=8069", compose.read_text(encoding="utf-8"))
                self.runner.statuses["odoo-DEMO"] = "running"
            return stream(command, cwd=cwd, log=log)

        self.runner.stream = check_compose
        self.runner.statuses["postgresql-DEMO"] = "running"
        self.label_capture("8069")

        self.service.start_project("DEMO", log=lambda _line: None)

        self.assertFalse(
            has_command_tail([command for command, _cwd in self.runner.streams], ["up", "-d", "--no-deps", "odoo-DEMO"])
        )

    def test_websocket_recreation_recovers_the_replacement_after_docker_removal(self):
        (self.project_path / "compose.yml").write_text(WEBSOCKET_COMPOSE, encoding="utf-8")
        self.label_capture("8072")
        self.runner.compose_container_ids = ["replacement"]
        self.runner.compose_up_output = ["Error response from daemon: removal of container abcd is already in progress"]
        self.runner.stream_codes = [1, 0, 0]
        capture = self.runner.capture
        canonical_status = iter([(0, "removing"), (1, "")])

        def inspect_replacement(command, cwd=None, timeout=10):
            if command[-2:] == ["{{.State.Status}}", "odoo-DEMO"]:
                return next(canonical_status)
            if command[-1] == "replacement" and ".Name" in command[-2]:
                return 0, f"/0123456789ab_odoo-DEMO\tcreated\todoo-DEMO\t{self.project_path}\n"
            return capture(command, cwd=cwd, timeout=timeout)

        self.runner.capture = inspect_replacement
        with patch("odoo_manager_core.project_service.jobs.sleep") as sleep:
            self.assertTrue(self.service.align_websocket_route("DEMO"))

        sleep.assert_called_once_with(2)
        self.assertEqual(
            [["rename", "replacement", "odoo-DEMO"], ["start", "odoo-DEMO"]],
            [command[1:] for command, _cwd in self.runner.streams[-2:]],
        )

    def test_container_recovery_ignores_a_replacement_from_another_directory(self):
        self.runner.compose_container_ids = ["other"]
        self.runner.container_working_dirs["other"] = (
            f"/0123456789ab_odoo-DEMO\trunning\todoo-DEMO\t{self.root / 'other'}"
        )

        self.assertFalse(self.service.recover_odoo_container_name("DEMO", "odoo-DEMO"))
        self.assertFalse(self.runner.streams)

    def test_container_still_on_the_old_port_is_recreated_after_an_earlier_compose_fix(self):
        # Le compose corrigé lors d'un démarrage interrompu : le conteneur garde son ancienne étiquette.
        (self.project_path / "compose.yml").write_text(
            set_websocket_route_port(WEBSOCKET_COMPOSE, 8069), encoding="utf-8"
        )
        self.label_capture("8072")

        self.assertTrue(self.service.align_websocket_route("DEMO", log=lambda _line: None))
        self.assertEqual(["compose", "up", "-d", "--no-deps", "odoo-DEMO"], self.runner.streams[-1][0][1:])

    def test_odoo_launch_records_early_output_and_exit_status(self):
        self.runner.odoo_server_running = False
        self.runner.odoo_port_ready = True

        self.service.start_odoo_server("DEMO", log=lambda _line: None)

        launch = next(
            command
            for command, _cwd in self.runner.streams
            if command[1:3] == ["exec", "-e"] and "LOG_ATTACHMENTS=False" in command
        )
        self.assertEqual(launch[-3:-1], ["sh", "-lc"])
        self.assertIn(f": > {ODOO_STARTUP_LOG}", launch[-1])
        self.assertIn(f"> {ODOO_STARTUP_STATUS}", launch[-1])
        self.assertIn("/home/_venv/bin/python /home/odoo/srv/server/odoo/odoo-bin", launch[-1])
        self.assertIn("--logfile=/home/odoo/srv/data/odoo.log", launch[-1])

    def test_odoo_launch_can_disable_cron_workers_during_safe_restore(self):
        self.runner.odoo_server_running = False
        self.runner.odoo_port_ready = True

        self.service.start_odoo_server("DEMO", log=lambda _line: None, disable_cron=True)

        launch = next(
            command
            for command, _cwd in self.runner.streams
            if command[1:3] == ["exec", "-e"] and "LOG_ATTACHMENTS=False" in command
        )
        self.assertEqual(launch[-1].count("--max-cron-threads=0"), 1)

    def make_traefik_service(self, compose_text):
        traefik = self.root / "docker-local-tools" / "traefik"
        traefik.mkdir(parents=True)
        (traefik / "docker-compose.yml").write_text(compose_text, encoding="utf-8")
        return ProjectService(self.settings, self.root, traefik_dir=traefik, runner=self.runner), traefik

    def traefik_runtime_compose(self):
        return (self.root / ".odoo_manager_runtime" / "traefik.compose.yml").read_text(encoding="utf-8")

    def test_traefik_is_started_from_a_copy_bound_to_loopback_without_touching_its_repository(self):
        service, traefik = self.make_traefik_service(
            "services:\n  traefik:\n    image: traefik:3.6\n    ports:\n      - 80:80   # HTTP\n"
            "    volumes:\n      - ./traefik.yml:/etc/traefik/traefik.yml:ro\n"
        )
        # Surcharge `ports: !override` des versions précédentes : remplacée par la copie.
        legacy = self.root / ".odoo_manager_runtime" / "traefik-loopback.compose.yml"
        legacy.parent.mkdir(parents=True)
        legacy.write_text("services: {}\n", encoding="utf-8")

        service.start_traefik(log=lambda _line: None)

        command = next(command for command, _cwd in self.runner.streams if "up" in command)
        runtime = self.root / ".odoo_manager_runtime" / "traefik.compose.yml"
        self.assertEqual(["compose", "-f", str(runtime), "--project-directory", str(traefik), "up", "-d"], command[1:])
        self.assertIn(
            '    ports:\n      - "127.0.0.1:80:80"\n    volumes:\n      - ./traefik.yml:',
            self.traefik_runtime_compose(),
        )
        self.assertIn("    image: traefik:3.6\n", self.traefik_runtime_compose())
        self.assertFalse(legacy.exists())
        # Aucune version de Docker Compose n'est exigée.
        self.assertFalse(any("version" in command for command, _cwd, _timeout in self.runner.captures))
        self.assertEqual(["docker-compose.yml"], sorted(path.name for path in traefik.iterdir()))

    def test_traefik_ports_are_left_unchanged_when_they_cannot_be_read(self):
        for compose_text in (
            "services:\n  proxy:\n    image: traefik\n",
            "services:\n  traefik:\n    ports:\n      - ${HTTP_PORT:-80}:80\n",
        ):
            with self.subTest(compose_text=compose_text):
                self.runner.streams.clear()
                service, traefik = self.make_traefik_service(compose_text)
                logs = []
                service.start_traefik(log=logs.append)
                command = next(command for command, _cwd in self.runner.streams if "up" in command)
                self.assertNotIn("-f", command)
                self.assertTrue(any("laissés tels quels" in line for line in logs))
                (traefik / "docker-compose.yml").unlink()
                traefik.rmdir()
                traefik.parent.rmdir()

    def test_traefik_custom_host_port_is_kept_and_used_for_project_urls(self):
        service, traefik = self.make_traefik_service(
            'services:\n  traefik:\n    container_name: traefik\n    ports:\n      - "8080:80"\n'
        )
        (self.project_path / "compose.yml").write_text(
            "labels:\n  - rule=Host(`dev.DEMO.localhost`)\n", encoding="utf-8"
        )
        managed = str(traefik)
        self.runner.traefik_containers = [traefik_container(state="exited", ports="", working_dir=managed)]
        self.runner.traefik_containers_after_up = [
            traefik_container(ports="127.0.0.1:8080->80/tcp", working_dir=managed)
        ]
        logs = []

        self.assertEqual("http://dev.DEMO.localhost:8080/", service.project_url("DEMO"))
        service.start_traefik(log=logs.append)

        self.assertIn('    ports:\n      - "127.0.0.1:8080:80"\n', self.traefik_runtime_compose())
        self.assertNotIn("127.0.0.1:80:80", self.traefik_runtime_compose())
        self.assertTrue(any("port HTTP 8080 (port personnalisé)" in line for line in logs))
        self.assertEqual("http://dev.DEMO.localhost:8080/", service.project_url("DEMO"))

    def test_existing_compatible_traefik_is_reused_instead_of_starting_a_second_one(self):
        service, _traefik = self.make_traefik_service(
            "services:\n  traefik:\n    container_name: traefik\n    ports:\n      - 80:80\n"
        )
        self.runner.traefik_containers = [
            traefik_container(
                name="proxy", ports="0.0.0.0:8000->80/tcp, :::8000->80/tcp", working_dir="/home/demo/proxy"
            ),
        ]
        logs = []

        service.start_traefik(log=logs.append)

        self.assertFalse(any("up" in command for command, _cwd in self.runner.streams))
        self.assertTrue(any("Instance Traefik existante détectée : proxy" in line for line in logs))
        self.assertEqual("http://dev.DEMO.localhost:8000/", service.project_url("DEMO"))

    def test_incompatible_traefik_holding_the_port_leaves_traefik_another_port(self):
        service, _traefik = self.make_traefik_service(
            "services:\n  traefik:\n    container_name: traefik\n    ports:\n      - 80:80\n"
        )
        self.runner.traefik_containers = [
            traefik_container(name="edge", ports="0.0.0.0:80->80/tcp", networks="proxy", labels=""),
        ]
        self.runner.traefik_arguments = {"id-edge": '["--entrypoints.http.address=:80"]\t[]'}
        logs = []

        service.start_traefik(log=logs.append)

        self.assertIn(
            '"127.0.0.1:8080:80"  # à la place du port 80, déjà utilisé sur cette machine',
            self.traefik_runtime_compose(),
        )
        self.assertTrue(any("aucun entrypoint « web »" in line for line in logs))
        self.assertTrue(
            any(
                "Le port 80 de cette machine est déjà utilisé par le conteneur Traefik edge" in line
                and "Traefik utilise le port 8080 à la place" in line
                for line in logs
            )
        )
        self.assertTrue(any(command[-2:] == ["up", "-d"] for command, _cwd in self.runner.streams))

    def make_busy_port_service(self, busy_ports, compose_ports="      - 80:80\n"):
        traefik = self.root / "docker-local-tools" / "traefik"
        traefik.mkdir(parents=True, exist_ok=True)
        (traefik / "docker-compose.yml").write_text(
            f"services:\n  traefik:\n    container_name: traefik\n    ports:\n{compose_ports}", encoding="utf-8"
        )
        service = ProjectService(
            self.settings,
            self.root,
            traefik_dir=traefik,
            runner=self.runner,
            port_in_use=lambda port: port in busy_ports,
        )
        return service, traefik

    def test_port_taken_by_another_service_is_replaced_by_a_free_one(self):
        # 8080 est pris lui aussi, 8081 par le tableau de bord de ce même compose.
        service, traefik = self.make_busy_port_service(
            {80, 8080}, compose_ports='      - "80:80"\n      - "8081:8081"\n'
        )
        (self.project_path / "compose.yml").write_text(
            "labels:\n  - rule=Host(`dev.DEMO.localhost`)\n", encoding="utf-8"
        )
        self.runner.published_port_owners = {"80": "nginx-legacy"}
        self.runner.traefik_containers_after_up = [
            traefik_container(ports="127.0.0.1:8082->80/tcp", working_dir=str(traefik))
        ]
        logs = []

        service.start_traefik(log=logs.append)

        self.assertIn('"127.0.0.1:8082:80"  # à la place du port 80', self.traefik_runtime_compose())
        self.assertIn('"127.0.0.1:8081:8081"\n', self.traefik_runtime_compose())
        self.assertIn(
            "Le port 80 de cette machine est déjà utilisé par le conteneur Docker nginx-legacy : "
            "Traefik utilise le port 8082 à la place.",
            logs,
        )
        self.assertEqual("http://dev.DEMO.localhost:8082/", service.project_url("DEMO"))
        # Traefik arrêté, les adresses gardent le port de remplacement jusqu'au prochain démarrage.
        self.assertEqual(8082, service.traefik_http_port_from_config())

    def test_port_set_by_hand_and_taken_too_is_replaced_without_docker_version_check(self):
        # Poste où le compose avait été passé à "8080:80" sur conseil d'un ancien message, 8080 étant pris lui aussi.
        service, _traefik = self.make_busy_port_service({80, 8080}, compose_ports='      - "8080:80"\n')
        logs = []

        service.start_traefik(log=logs.append)

        self.assertIn('"127.0.0.1:8081:80"  # à la place du port 8080', self.traefik_runtime_compose())
        self.assertIn(
            "Le port 8080 de cette machine est déjà utilisé par un autre service : Traefik utilise le port 8081 à la place.",
            logs,
        )
        self.assertFalse(any("version" in command for command, _cwd, _timeout in self.runner.captures))

    def test_replacement_port_is_kept_while_the_configured_port_stays_taken(self):
        busy = {80}
        service, _traefik = self.make_busy_port_service(busy)
        runtime = self.root / ".odoo_manager_runtime" / "traefik.compose.yml"
        runtime.parent.mkdir(parents=True)
        runtime.write_text(
            "services:\n  traefik:\n    ports:\n"
            '      - "127.0.0.1:8085:80"  # à la place du port 80, déjà utilisé sur cette machine\n',
            encoding="utf-8",
        )
        logs = []

        service.start_traefik(log=logs.append)
        self.assertIn('"127.0.0.1:8085:80"  # à la place du port 80', self.traefik_runtime_compose())
        self.assertTrue(any("Traefik garde le port 8085" in line for line in logs))

        # Le port 80 libéré redevient celui de Traefik.
        busy.clear()
        service.start_traefik(log=logs.append)

        self.assertIn('      - "127.0.0.1:80:80"\n', self.traefik_runtime_compose())
        self.assertNotIn("à la place du port", self.traefik_runtime_compose())
        self.assertEqual(80, service.traefik_http_port_from_config())

    def test_running_traefik_keeps_its_replacement_port(self):
        # Le port 8080 répond : c'est ce Traefik lui-même, pas un autre service.
        service, traefik = self.make_busy_port_service({80, 8080})
        self.runner.traefik_containers = [traefik_container(ports="127.0.0.1:8080->80/tcp", working_dir=str(traefik))]

        service.start_traefik(log=lambda _line: None)

        self.assertIn('"127.0.0.1:8080:80"  # à la place du port 80', self.traefik_runtime_compose())

    def test_foreign_stopped_container_with_traefik_name_is_reported_before_compose(self):
        service, traefik = self.make_traefik_service(
            "services:\n  traefik:\n    container_name: traefik\n    ports:\n      - 80:80\n"
        )
        self.runner.traefik_containers = [traefik_container(state="exited", ports="", working_dir="/other/traefik")]

        with self.assertRaises(RuntimeError) as raised:
            service.start_traefik(log=lambda _line: None)

        self.assertIn("Un conteneur « traefik » existe déjà", str(raised.exception))
        self.assertIn("docker rm -f traefik", str(raised.exception))
        self.assertFalse(self.runner.streams)

    def test_stopped_traefik_from_a_moved_docker_local_tools_is_replaced(self):
        service, traefik = self.make_traefik_service(
            "services:\n  traefik:\n    container_name: traefik\n    ports:\n      - 80:80\n"
        )
        self.runner.traefik_containers = [
            traefik_container(state="exited", ports="", working_dir="/old/docker-local-tools/traefik")
        ]

        service.start_traefik(log=lambda _line: None)

        self.assertTrue(any(command[1:] == ["rm", "traefik"] for command, _cwd, _timeout in self.runner.captures))
        self.assertTrue(any(command[-2:] == ["up", "-d"] for command, _cwd in self.runner.streams))

    def test_project_check_follows_traefik_to_its_real_port(self):
        self.runner.traefik_containers = [traefik_container(ports="127.0.0.1:8081->80/tcp")]
        urls = []

        def probe(url):
            urls.append(url)
            return (303, "") if ":8081/" in url else (0, "refused")

        service = ProjectService(self.settings, self.root, runner=self.runner, http_probe=probe)
        service.use_traefik_instance(None)

        service.wait_project_http("DEMO", log=lambda _line: None, sleep=lambda _seconds: None)

        self.assertEqual("http://dev.DEMO.localhost:8081/web/login", urls[-1])
        self.assertLess(len(urls), 10)

    def test_project_check_stops_when_nothing_can_serve_the_route(self):
        cases = (
            ((0, "refused"), [], "Rien n'écoute sur le port 80", 4),
            ((404, ""), [], "aucun conteneur Traefik n'est démarré", 20),
            ((404, ""), [traefik_container(networks="proxy")], "absent du réseau traefik-local", 20),
            ((404, ""), [traefik_container(labels="")], "odoo-forward@docker", 20),
        )
        for probe_result, containers, expected, stop_after in cases:
            with self.subTest(expected=expected):
                self.runner.traefik_containers = containers
                probes = []
                service = ProjectService(
                    self.settings,
                    self.root,
                    runner=self.runner,
                    http_probe=lambda url, result=probe_result, probes=probes: probes.append(url) or result,
                )

                with self.assertRaises(RuntimeError) as raised:
                    service.wait_project_http("DEMO", log=lambda _line: None, sleep=lambda _seconds: None)

                self.assertIn(expected, str(raised.exception))
                # Une probe toutes les 2 s jusqu'au diagnostic, plus la sonde de l'API Traefik éventuelle.
                self.assertLessEqual(len(probes), stop_after // 2 + 2)

    def test_running_traefik_with_lost_port_forwarding_keeps_waiting_after_restart(self):
        self.runner.statuses = {"traefik": "running"}
        self.runner.traefik_containers = [traefik_container()]
        probes = []
        service = ProjectService(
            self.settings,
            self.root,
            runner=self.runner,
            http_probe=lambda url: probes.append(url) or (0, "reset"),
        )

        with self.assertRaises(RuntimeError) as raised:
            service.wait_project_http("DEMO", max_wait=30, log=lambda _line: None, sleep=lambda _seconds: None)

        self.assertIn("Rien n'écoute sur le port 80", str(raised.exception))
        self.assertEqual(1, sum(command[-2:] == ["restart", "traefik"] for command, _cwd in self.runner.streams))
        # 16 vérifications de la route sur 30 s, plus 1 sonde initiale et 15 sondes après le redémarrage.
        self.assertEqual(32, len(probes))

    def test_module_update_runs_explicit_odoo_command_and_restarts_server(self):
        self.runner.statuses = {
            "odoo-DEMO": "running",
            "postgresql-DEMO": "running",
        }
        self.runner.odoo_server_running = False
        self.runner.odoo_port_ready = True
        logs = []

        self.service.run_odoo_module_command(
            "DEMO",
            "PROTEX_20812",
            "sale_custom",
            option="-u",
            log=logs.append,
        )

        commands = [command for command, _cwd in self.runner.streams]
        update = next(command for command in commands if any("--stop-after-init" in argument for argument in command))
        self.assertEqual(update[-3:-1], ["bash", "-lc"])
        self.assertIn(
            "odoo_cli -c /home/odoo/srv/conf/odoo.conf -d PROTEX_20812 -u sale_custom --stop-after-init", update[-1]
        )
        self.assertIn("| tee /home/odoo/srv/data/odoo-manager-module-", update[-1])
        self.assertIn('exit "${PIPESTATUS[0]}"', update[-1])
        self.assertTrue(
            any("Équivalent: odoo -d PROTEX_20812 -u sale_custom --stop-after-init" in line for line in logs)
        )
        self.assertTrue(any("Redémarrage du serveur Odoo" in line for line in logs))

    def test_module_update_without_restart_leaves_odoo_stopped_even_on_failure(self):
        # Plusieurs bases enchaînées : l'appelant redémarre Odoo une seule fois, après la dernière.
        self.runner.statuses = {"odoo-DEMO": "running", "postgresql-DEMO": "running"}
        self.runner.odoo_server_running = False
        self.runner.odoo_port_ready = True
        logs = []

        self.service.run_odoo_module_command("DEMO", "demo", "sale_custom", log=logs.append, restart=False)
        self.runner.stream_codes = [255]
        with self.assertRaises(RuntimeError):
            self.service.run_odoo_module_command("DEMO", "demo", "sale_custom", log=logs.append, restart=False)

        self.assertFalse(any("Démarrage du serveur Odoo" in line for line in logs))
        self.assertFalse(any("Redémarrage du serveur Odoo" in line for line in logs))

    def test_module_update_failure_reports_odoo_error_after_restart(self):
        self.runner.statuses = {"odoo-DEMO": "running", "postgresql-DEMO": "running"}
        self.runner.odoo_server_running = False
        self.runner.odoo_port_ready = True
        self.runner.stream_codes = [255]
        self.runner.stream_output = [
            "2026-09-15 ERROR demo odoo.modules: unable to load module",
            "Traceback (most recent call last):",
            "ModuleNotFoundError: No module named 'missing_dependency'",
        ]
        logs = []

        with self.assertRaisesRegex(RuntimeError, "ModuleNotFoundError.*missing_dependency"):
            self.service.run_odoo_module_command(
                "DEMO",
                "demo",
                "all",
                option="-u",
                log=logs.append,
            )

        self.assertTrue(any("Redémarrage du serveur Odoo" in line for line in logs))
        self.assertTrue(any("Échec de la commande Odoo (code 255)" in line for line in logs))
        self.assertTrue(any("Journal complet de cette commande" in line for line in logs))
        self.assertFalse(any("Sortie du dernier lancement Odoo" in line for line in logs))

    PARTIAL_IMPORT_OUTPUT = [
        "2026-10-22 11:55:57,879 225 CRITICAL akaaz odoo.service.server: Failed to initialize database `akaaz`.",
        "Traceback (most recent call last):",
        '  File "/home/odoo/srv/server/addons/akaaz_base/models/__init__.py", line 1, in <module>',
        "    from . import product_product, stock_rule, stock_landed_cost",
        "ImportError: cannot import name 'stock_landed_cost' from partially initialized module "
        "'odoo.addons.akaaz_base.models' (most likely due to a circular import) "
        "(/home/odoo/srv/server/addons/akaaz_base/models/__init__.py)",
    ]

    def test_missing_imported_file_replaces_the_circular_import_message(self):
        # Fusion de branches qui garde l'import d'un fichier supprimé : Python accuse un import circulaire.
        self.runner.statuses = {"odoo-DEMO": "running", "postgresql-DEMO": "running"}
        self.runner.odoo_server_running = False
        self.runner.stream_codes = [255]
        self.runner.stream_output = self.PARTIAL_IMPORT_OUTPUT
        self.runner.absent_container_files = {"/home/odoo/srv/server/addons/akaaz_base/models/stock_landed_cost"}
        logs = []

        with self.assertRaises(RuntimeError) as raised:
            self.service.run_odoo_module_command("DEMO", "akaaz", "akaaz_base", log=logs.append)

        message = str(raised.exception)
        self.assertIn("Le module akaaz_base demande le fichier models/stock_landed_cost.py", message)
        self.assertIn("retire « stock_landed_cost » de models/__init__.py", message)
        self.assertNotIn("circular import", message)
        # Le message d'Odoo reste dans le journal de la tâche pour qui veut le détail.
        self.assertTrue(any("circular import" in line for line in logs))

    def test_real_circular_import_keeps_the_odoo_message(self):
        self.runner.statuses = {"odoo-DEMO": "running", "postgresql-DEMO": "running"}
        self.runner.odoo_server_running = False
        self.runner.stream_codes = [255]
        self.runner.stream_output = self.PARTIAL_IMPORT_OUTPUT

        with self.assertRaisesRegex(RuntimeError, "circular import") as raised:
            self.service.run_odoo_module_command("DEMO", "akaaz", "akaaz_base", log=lambda _line: None)

        self.assertNotIn("demande le fichier", str(raised.exception))

    def add_module(self, folder, name):
        module = self.project_path / "odoo/addons-store" / folder / name
        module.mkdir(parents=True)
        (module / "__manifest__.py").write_text("{'name': 'Recette'}")
        return module

    def test_module_link_refused_by_odoo_is_renamed_before_the_command(self):
        # Odoo 19 s'arrête sur « Invalid module name: sudokeys-recette » quel que soit le module demandé.
        self.add_module("sudokeys-recette", "")
        addons = self.project_path / "odoo/addons"
        addons.mkdir(parents=True)
        # Lien de dossier, chemin aux séparateurs du système : sous Windows, un lien de fichier ne se parcourt pas.
        target = Path("..", "addons-store", "sudokeys-recette")
        (addons / "sudokeys-recette").symlink_to(target, target_is_directory=True)
        (addons / "notes-perso.txt").write_text("pas un module")
        self.runner.statuses = {"odoo-DEMO": "running", "postgresql-DEMO": "running"}
        self.runner.odoo_server_running = False
        logs = []

        self.service.run_odoo_module_command("DEMO", "demo", "sudokeys-recette", option="-i", log=logs.append)

        self.assertFalse((addons / "sudokeys-recette").is_symlink())
        self.assertTrue((addons / "sudokeys_recette/__manifest__.py").is_file())
        self.assertTrue((addons / "notes-perso.txt").is_file())
        install = [command for command, _cwd in self.runner.streams if "--stop-after-init" in command[-1]]
        self.assertIn("-d demo -i sudokeys_recette --stop-after-init", install[-1][-1])
        self.assertIn("Odoo refuse le nom de module « sudokeys-recette » : lien renommé en « sudokeys_recette ».", logs)

    def test_module_link_already_present_under_the_accepted_name_is_dropped(self):
        self.add_module("sudokeys-recette", "")
        addons = self.project_path / "odoo/addons"
        addons.mkdir(parents=True)
        for name in ("sudokeys-recette", "sudokeys_recette"):
            (addons / name).symlink_to(Path("..", "addons-store", "sudokeys-recette"), target_is_directory=True)

        self.assertEqual("sale", self.service.repair_invalid_module_links("DEMO", "sale"))

        self.assertEqual(["sudokeys_recette"], sorted(entry.name for entry in addons.iterdir()))

    def test_repository_alias_uses_existing_module_name(self):
        # Le dépôt s'appelle sudokeys-recette, mais le module et ses XML IDs s'appellent sudokeys_uat.
        self.add_module("sudokeys_uat", "")
        addons = self.project_path / "odoo/addons"
        addons.mkdir(parents=True)
        source = Path("..", "addons-store", "sudokeys_uat")
        (addons / "sudokeys_uat").symlink_to(source, target_is_directory=True)
        (addons / "sudokeys-recette").symlink_to(source, target_is_directory=True)
        self.runner.statuses = {"odoo-DEMO": "running", "postgresql-DEMO": "running"}
        self.runner.odoo_server_running = False
        logs = []

        self.service.run_odoo_module_command("DEMO", "demo", "sudokeys-recette", option="-i", log=logs.append)

        self.assertFalse((addons / "sudokeys-recette").is_symlink())
        self.assertFalse((addons / "sudokeys_recette").exists())
        self.assertTrue((addons / "sudokeys_uat").is_symlink())
        install = [command for command, _cwd in self.runner.streams if "--stop-after-init" in command[-1]]
        self.assertIn("-d demo -i sudokeys_uat --stop-after-init", install[-1][-1])
        self.assertTrue(any("déjà relié sous « sudokeys_uat »" in line for line in logs))

    def test_repository_folder_uses_module_namespace_from_manifest_assets(self):
        module = self.add_module("sudokeys-recette", "")
        (module / "static/src").mkdir(parents=True)
        (module / "__manifest__.py").write_text(
            "{'name': 'Recette', 'assets': {'web.assets_backend': ['sudokeys_uat/static/src/**/*']}}"
        )
        addons = self.project_path / "odoo/addons"
        addons.mkdir(parents=True)
        (addons / "sudokeys-recette").symlink_to(
            Path("..", "addons-store", "sudokeys-recette"), target_is_directory=True
        )
        self.runner.statuses = {"odoo-DEMO": "running", "postgresql-DEMO": "running"}
        self.runner.odoo_server_running = False

        self.service.run_odoo_module_command("DEMO", "demo", "sudokeys-recette", option="-i")

        self.assertTrue((addons / "sudokeys_uat").is_symlink())
        self.assertFalse((addons / "sudokeys_recette").exists())
        install = [command for command, _cwd in self.runner.streams if "--stop-after-init" in command[-1]]
        self.assertIn("-d demo -i sudokeys_uat --stop-after-init", install[-1][-1])

    def test_install_reports_module_skipped_even_when_odoo_exits_successfully(self):
        self.runner.statuses = {"odoo-DEMO": "running", "postgresql-DEMO": "running"}
        self.runner.odoo_server_running = False
        self.runner.database_query_outputs["SELECT name || '|' || state FROM ir_module_module WHERE name IN"] = (
            "sudokeys_uat|to install"
        )

        with self.assertRaisesRegex(OdooError, "sudokeys_uat \\(to install\\)"):
            self.service.run_odoo_module_command("DEMO", "demo", "sudokeys_uat", option="-i")

    def test_module_folder_refused_by_odoo_stops_with_the_name_to_use(self):
        addons = self.project_path / "odoo/addons"
        (addons / "sudokeys-recette").mkdir(parents=True)
        (addons / "sudokeys-recette/__manifest__.py").write_text("{'name': 'Recette'}")

        with self.assertRaisesRegex(RuntimeError, "Renomme ce dossier en « sudokeys_recette »"):
            self.service.repair_invalid_module_links("DEMO", "sale")
        self.assertTrue((addons / "sudokeys-recette").is_dir())

    STALE_VIEW_FIELD_OUTPUT = [
        "2026-10-29 13:57:56,406 2588 CRITICAL demo odoo.service.server: Failed to initialize database `demo`.",
        "Traceback (most recent call last):",
        "odoo.tools.convert.ParseError: while parsing "
        "/home/odoo/srv/server/addons/sudokeys_pilotage/views/res_config_settings.xml:3",
        "Erreur lors de la validation de la vue :",
        '<form string="Settings" class="oe_form_configuration" js_class="base_settings">',
        "Le champ `payslip_generate_and_send_trigger` n'existe pas",
        "View error context:",
    ]

    def test_view_field_from_an_older_local_module_names_that_module(self):
        # Base copiée de la production : la vue de hr_payroll en base cite un champ que le code
        # Enterprise local, plus ancien, ne définit pas. Odoo accuse le module installé.
        self.runner.statuses = {"odoo-DEMO": "running", "postgresql-DEMO": "running"}
        self.runner.odoo_server_running = False
        self.runner.stream_codes = [255]
        self.runner.stream_output = self.STALE_VIEW_FIELD_OUTPUT
        self.runner.database_query_outputs = {"'payslip_generate_and_send_trigger'": "hr_payroll\n"}
        logs = []

        with self.assertRaises(RuntimeError) as raised:
            self.service.run_odoo_module_command("DEMO", "demo", "sudokeys_pilotage", option="-i", log=logs.append)

        message = str(raised.exception)
        self.assertIn("créé dans cette base par le module hr_payroll", message)
        self.assertIn("relance en mettant aussi à jour hr_payroll", message)
        self.assertNotIn("sudokeys_pilotage", message)
        self.assertTrue(any("payslip_generate_and_send_trigger` n'existe pas" in line for line in logs))

    def test_view_field_unknown_to_the_database_keeps_the_odoo_message(self):
        # Faute de frappe dans la vue du module lui-même : aucun module de la base n'a créé le champ.
        self.runner.statuses = {"odoo-DEMO": "running", "postgresql-DEMO": "running"}
        self.runner.odoo_server_running = False
        self.runner.stream_codes = [255]
        self.runner.stream_output = self.STALE_VIEW_FIELD_OUTPUT
        self.runner.database_query_outputs = {"'payslip_generate_and_send_trigger'": ""}

        with self.assertRaisesRegex(RuntimeError, "n'existe pas") as raised:
            self.service.run_odoo_module_command("DEMO", "demo", "sudokeys_pilotage", log=lambda _line: None)

        self.assertNotIn("créé dans cette base", str(raised.exception))

    def test_view_field_of_the_module_being_updated_keeps_the_odoo_message(self):
        self.runner.statuses = {"odoo-DEMO": "running", "postgresql-DEMO": "running"}
        self.runner.odoo_server_running = False
        self.runner.stream_codes = [255]
        self.runner.stream_output = self.STALE_VIEW_FIELD_OUTPUT
        self.runner.database_query_outputs = {"'payslip_generate_and_send_trigger'": "hr_payroll\n"}

        with self.assertRaisesRegex(RuntimeError, "n'existe pas") as raised:
            self.service.run_odoo_module_command("DEMO", "demo", "sudokeys_pilotage,hr_payroll", log=lambda _line: None)

        self.assertNotIn("créé dans cette base", str(raised.exception))

    def test_module_error_survives_long_shutdown_output(self):
        self.runner.statuses = {"odoo-DEMO": "running", "postgresql-DEMO": "running"}
        self.runner.odoo_server_running = False
        self.runner.stream_codes = [255]
        self.runner.stream_output = [
            "2026-09-15 ERROR demo odoo.modules: Failed to initialize database",
            "ImportError: missing Odoo dependency",
            *[f"2026-09-15 INFO demo shutdown line {index}" for index in range(250)],
        ]
        with self.assertRaisesRegex(RuntimeError, "ImportError: missing Odoo dependency"):
            self.service.run_odoo_module_command("DEMO", "demo", "all", log=lambda _line: None)

    def test_module_error_keeps_psycopg2_exception_not_ending_in_error(self):
        # pgvector manquant (module IA) : PostgreSQL lève InsufficientPrivilege, une classe sans
        # suffixe « Error ». Sans elle, seule la ligne CRITICAL générique remontait et la création
        # automatique de l'extension (qui lit ce message) ne se déclenchait jamais.
        self.runner.statuses = {"odoo-DEMO": "running", "postgresql-DEMO": "running"}
        self.runner.odoo_server_running = False
        self.runner.stream_codes = [255]
        self.runner.stream_output = [
            "2026-09-23 11:54:18,900 386 ERROR demo odoo.modules.registry: Failed to load registry",
            "2026-09-23 11:54:18,959 386 CRITICAL demo odoo.service.server: Failed to initialize database `demo`.",
            "Traceback (most recent call last):",
            '  File "/home/odoo/srv/server/odoo/odoo/service/server.py", line 1500, in preload_registries',
            "    registry = Registry.new(dbname, update_module=update_module)",
            'psycopg2.errors.InsufficientPrivilege: permission denied to create extension "vector"',
            "HINT:  Must be superuser to create this extension.",
        ]
        with self.assertRaisesRegex(RuntimeError, 'permission denied to create extension "vector"'):
            self.service.run_odoo_module_command("DEMO", "demo", "ai_app", option="-i", log=lambda _line: None)

    def test_failure_reason_keeps_psycopg2_exception_not_ending_in_error(self):
        reason = self.service.odoo_command_failure_reason(
            [
                "2026-09-23 11:54:18,959 386 CRITICAL demo odoo.service.server: Failed to initialize database `demo`.",
                "Traceback (most recent call last):",
                'psycopg2.errors.InsufficientPrivilege: permission denied to create extension "vector"',
            ]
        )
        self.assertIn('permission denied to create extension "vector"', reason)

    def test_failure_reason_names_the_original_cause_of_a_chained_parse_error(self):
        reason = self.service.odoo_command_failure_reason(
            [
                "2026-09-23 16:02:39,524 412 CRITICAL sodial odoo.service.server: Failed to initialize database `sodial`.",
                "Traceback (most recent call last):",
                '  File "/home/odoo/srv/server/odoo/odoo/tools/convert.py", line 608, in _tag_root',
                "ValueError: External ID not found in the system: sodial_stock.action_report_delivery_bundle",
                "",
                "The above exception was the direct cause of the following exception:",
                "",
                "Traceback (most recent call last):",
                '  File "/home/odoo/srv/server/odoo/odoo/service/server.py", line 1591, in preload_registries',
                "odoo.tools.convert.ParseError: while parsing /home/odoo/srv/server/addons/sodial_stock/views/x.xml:4",
            ]
        )
        self.assertIn("ParseError", reason)
        self.assertIn(
            "cause d'origine : ValueError: External ID not found in the system: "
            "sodial_stock.action_report_delivery_bundle",
            reason,
        )

    def test_failure_reason_without_chained_traceback_adds_no_origin(self):
        reason = self.service.odoo_command_failure_reason(
            [
                "2026-09-23 11:54:18,959 386 CRITICAL demo odoo.service.server: Failed to initialize database `demo`.",
                "Traceback (most recent call last):",
                "KeyError: 'sign.request'",
            ]
        )
        self.assertNotIn("cause d'origine", reason)

    def test_info_filestore_traceback_is_not_reported_as_module_failure(self):
        reason = self.service.odoo_command_failure_reason(
            [
                "2026-09-15 13:29:13 INFO demo ir_attachment: _file_gc could not unlink",
                "Traceback (most recent call last):",
                "FileNotFoundError: missing filestore item",
            ]
        )
        self.assertIn("Cause non présente", reason)

    def test_module_update_failure_without_odoo_output_points_to_job_logs(self):
        self.runner.statuses = {"odoo-DEMO": "running", "postgresql-DEMO": "running"}
        self.runner.odoo_server_running = False
        self.runner.odoo_port_ready = True
        self.runner.stream_codes = [255]

        with self.assertRaisesRegex(RuntimeError, "Cause non présente.*Logs de cette tâche"):
            self.service.run_odoo_module_command(
                "DEMO",
                "demo",
                "all",
                option="-u",
                log=lambda _line: None,
            )

    def test_module_update_reneutralizes_an_already_neutralized_database_before_restart(self):
        self.runner.statuses = {
            "odoo-DEMO": "running",
            "postgresql-DEMO": "running",
        }
        self.runner.odoo_server_running = False
        self.runner.odoo_port_ready = True
        self.runner.database_query_outputs = {
            "(SELECT count(*) FROM ir_cron": "true|0|0",
            "database.is_neutralized": "true",
            "to_regclass('public.fetchmail_server')": "absent",
        }
        logs = []

        self.service.run_odoo_module_command(
            "DEMO",
            "PROTEX_20812",
            "sale_custom",
            option="-u",
            log=logs.append,
        )

        commands = [command for command, _cwd in self.runner.streams]
        update_index = next(
            index
            for index, command in enumerate(commands)
            if any("--stop-after-init" in argument for argument in command)
        )
        neutralize_index = next(
            index for index, command in enumerate(commands) if "ODOO_MANAGER_NEUTRALIZATION_DONE" in command[-1]
        )
        restart_index = next(index for index, command in enumerate(commands) if ODOO_STARTUP_LOG in command[-1])
        self.assertLess(update_index, neutralize_index)
        self.assertLess(neutralize_index, restart_index)
        self.assertTrue(any("nouvelle passe après l'opération module" in line for line in logs))

    def test_module_uninstall_runs_odoo_shell_and_restarts_server(self):
        self.runner.statuses = {
            "odoo-DEMO": "running",
            "postgresql-DEMO": "running",
        }
        self.runner.odoo_server_running = False
        self.runner.odoo_port_ready = True
        logs = []

        self.service.run_odoo_uninstall_command(
            "DEMO",
            "PROTEX_20812",
            "sale_custom",
            log=logs.append,
        )

        commands = [command for command, _cwd in self.runner.streams]
        uninstall = next(command for command in commands if "odoo_cli shell" in command[-1])
        self.assertIn("ODOO_DB_NAME=PROTEX_20812", uninstall)
        self.assertIn("MODULE_NAMES=sale_custom", uninstall)
        self.assertIn('odoo_cli shell -c /home/odoo/srv/conf/odoo.conf -d "$ODOO_DB_NAME" --no-http', uninstall[-1])
        self.assertIn("installed.button_immediate_uninstall()", uninstall[-1])
        self.assertIn("/home/_venv/bin/python /home/odoo/srv/server/odoo/odoo-bin", uninstall[-1])
        self.assertIn("/home/_venv/bin/python /home/odoo/srv/server/odoo/odoo-bin", uninstall[-1])
        self.assertTrue(any("Redémarrage du serveur Odoo" in line for line in logs))

    def test_module_translation_reset_adds_i18n_overwrite_before_stop_after_init(self):
        self.runner.statuses = {"odoo-DEMO": "running", "postgresql-DEMO": "running"}
        self.runner.odoo_server_running = False
        self.runner.odoo_port_ready = True
        logs = []

        self.service.run_odoo_module_command(
            "DEMO",
            "PROTEX_20812",
            "sale_custom",
            option="-u",
            log=logs.append,
            overwrite_translations=True,
        )

        commands = [command for command, _cwd in self.runner.streams]
        update = next(command for command in commands if any("--stop-after-init" in argument for argument in command))
        self.assertIn("-u sale_custom --i18n-overwrite --stop-after-init", update[-1])
        self.assertTrue(
            any(
                "Équivalent: odoo -d PROTEX_20812 -u sale_custom --i18n-overwrite --stop-after-init" in line
                for line in logs
            )
        )

    def test_asset_regeneration_unlinks_web_asset_attachments(self):
        self.runner.statuses = {"odoo-DEMO": "running", "postgresql-DEMO": "running"}
        self.runner.odoo_server_running = False
        self.runner.odoo_port_ready = True

        self.service.run_odoo_regenerate_assets("DEMO", "PROTEX_20812", log=lambda _line: None)

        commands = [command for command, _cwd in self.runner.streams]
        shell = next(command for command in commands if "odoo_cli shell" in command[-1])
        self.assertIn('("url", "=like", "/web/assets/%")', shell[-1])
        self.assertIn("attachments.unlink()", shell[-1])

    def test_admin_password_reset_passes_secret_by_env_and_masks_it_in_logs(self):
        self.runner.statuses = {"odoo-DEMO": "running", "postgresql-DEMO": "running"}
        self.runner.odoo_server_running = False
        self.runner.odoo_port_ready = True
        logs = []

        self.service.run_odoo_reset_admin_password("DEMO", "PROTEX_20812", "S3cret-Local", log=logs.append)

        commands = [command for command, _cwd in self.runner.streams]
        shell = next(command for command in commands if "odoo_cli shell" in command[-1])
        self.assertIn("ODOO_ADMIN_PASSWORD=S3cret-Local", shell)
        self.assertNotIn("S3cret-Local", shell[-1])
        self.assertIn('env.ref("base.user_admin"', shell[-1])
        self.assertFalse(any("S3cret-Local" in line for line in logs))
        self.assertTrue(any("ODOO_ADMIN_PASSWORD=********" in line for line in logs))

    def test_all_translations_reset_reloads_terms_of_installed_modules_without_update(self):
        self.runner.statuses = {"odoo-DEMO": "running", "postgresql-DEMO": "running"}
        self.runner.odoo_server_running = False
        self.runner.odoo_port_ready = True
        logs = []

        self.service.run_odoo_reset_all_translations("DEMO", "PROTEX_20812", ["fr_FR"], log=logs.append)

        commands = [command for command, _cwd in self.runner.streams]
        shell = next(command for command in commands if "odoo_cli shell" in command[-1])
        self.assertIn("ODOO_LANGUAGES=fr_FR", shell)
        self.assertIn('search([("state", "=", "installed")])', shell[-1])
        self.assertIn("modules._update_translations(languages, overwrite=True)", shell[-1])
        self.assertFalse(any("--stop-after-init" in command for command in commands))
        self.assertTrue(any("Langue(s): fr_FR" in line for line in logs))

    def test_test_user_uses_login_as_password_and_excludes_human_resources(self):
        self.runner.statuses = {"odoo-DEMO": "running", "postgresql-DEMO": "running"}
        self.runner.odoo_server_running = False
        self.runner.odoo_port_ready = True
        logs = []

        self.service.run_odoo_create_test_user("DEMO", "PROTEX_20812", "recette", log=logs.append)

        commands = [command for command, _cwd in self.runner.streams]
        shell = next(command for command in commands if "odoo_cli shell" in command[-1])
        self.assertIn("ODOO_TEST_USER_LOGIN=recette", shell)
        self.assertIn("ODOO_TEST_USER_SETTINGS=0", shell)
        self.assertIn('"password": login', shell[-1])
        self.assertIn('user.email = login if "@" in login else login + "@example.com"', shell[-1])
        self.assertIn('ref("base.module_category_human_resources")', shell[-1])
        self.assertIn('"payroll" in module', shell[-1])
        self.assertIn("raise SystemExit", shell[-1])
        self.assertTrue(any("identifiant recette, mot de passe recette" in line for line in logs))

    def test_test_user_can_receive_settings_access(self):
        self.runner.statuses = {"odoo-DEMO": "running", "postgresql-DEMO": "running"}
        self.runner.odoo_server_running = False
        self.runner.odoo_port_ready = True

        self.service.run_odoo_create_test_user(
            "DEMO", "PROTEX_20812", "recette", with_settings=True, log=lambda _line: None
        )

        shell = next(command for command, _cwd in self.runner.streams if "odoo_cli shell" in command[-1])
        self.assertIn("ODOO_TEST_USER_SETTINGS=1", shell)

    def test_test_user_rejects_empty_login(self):
        with self.assertRaises(ValueError):
            self.service.run_odoo_create_test_user("DEMO", "PROTEX_20812", "", log=lambda _line: None)

    def test_expired_database_fix_moves_date_and_disables_publisher_ping(self):
        self.runner.statuses = {"odoo-DEMO": "running", "postgresql-DEMO": "running"}
        self.runner.odoo_server_running = False
        self.runner.odoo_port_ready = True

        self.service.run_odoo_fix_expired_database("DEMO", "PROTEX_20812", log=lambda _line: None)

        shell = next(command for command, _cwd in self.runner.streams if "odoo_cli shell" in command[-1])
        self.assertIn('set_param("database.expiration_date", expiration)', shell[-1])
        self.assertIn(f"timedelta(days={DATABASE_EXPIRATION_DAYS})", shell[-1])
        self.assertIn('("model_id.model", "=", "publisher_warranty.contract")', shell[-1])
        self.assertIn('active.write({"active": False})', shell[-1])

    def test_odoo_start_cuts_contact_with_odoo_com_once_and_keeps_a_chosen_address(self):
        config = self.project_path / "odoo.conf"
        config.write_text("[options]\nadmin_passwd = odoo\n\n[queue_job]\nchannels = root:2\n", encoding="utf-8")

        self.service.block_odoo_pings("DEMO")
        self.service.block_odoo_pings("DEMO")

        self.assertEqual(
            "[options]\npublisher_warranty_url = http://127.0.0.1:9/\nadmin_passwd = odoo\n\n[queue_job]\nchannels = root:2\n",
            config.read_text(encoding="utf-8"),
        )
        config.write_text("[options]\npublisher_warranty_url = http://proxy/\n", encoding="utf-8")
        self.service.block_odoo_pings("DEMO")
        self.assertEqual("[options]\npublisher_warranty_url = http://proxy/\n", config.read_text(encoding="utf-8"))

    def test_admin_password_reset_rejects_empty_password(self):
        with self.assertRaises(ValueError):
            self.service.run_odoo_reset_admin_password("DEMO", "PROTEX_20812", "", log=lambda _line: None)

    def test_neutralization_uses_odoo_engine_verifies_guards_and_restarts_server(self):
        self.runner.statuses = {
            "odoo-DEMO": "running",
            "postgresql-DEMO": "running",
        }
        self.runner.odoo_server_running = False
        self.runner.odoo_port_ready = True
        self.runner.database_query_outputs = {
            "database.is_neutralized": "true|0|0",
            "to_regclass('public.fetchmail_server')": "present",
            "FROM fetchmail_server": "0",
        }
        logs = []

        self.service.run_odoo_neutralize_command(
            "DEMO",
            "PROTEX_20812",
            log=logs.append,
        )

        commands = [command for command, _cwd in self.runner.streams]
        neutralize = next(command for command in commands if "ODOO_MANAGER_NEUTRALIZATION_DONE" in command[-1])
        self.assertIn("ODOO_DB_NAME=PROTEX_20812", neutralize)
        self.assertIn("from odoo.modules.neutralize import neutralize_database", neutralize[-1])
        self.assertIn('env["ir.cron"].search([])', neutralize[-1])
        # Odoo 15 : write() sur un jeu vide d'ir.cron échoue en SQL (`WHERE id IN ()`).
        self.assertIn("    if crons:\n        crons.write", neutralize[-1])
        self.assertIn("    if outgoing:\n        outgoing.write", neutralize[-1])
        self.assertIn("dummies[1:].unlink()", neutralize[-1])
        # Le SMTP factice envoie vers Mailpit, sur le port 1025 qu'il utilise déjà.
        # Les SMTP factices archivés par les passes précédentes sont dédupliqués eux aussi.
        self.assertIn('env["ir.mail_server"].with_context(active_test=False).search(', neutralize[-1])
        self.assertIn('dummies[:1].write({"smtp_host": "mailpit", "active": True})', neutralize[-1])
        self.assertTrue(any("0 cron métier actif" in line for line in logs))
        # Odoo 12 à 15 et les modules OCA ne coupent pas la synchronisation bancaire eux-mêmes.
        queries = [command[-1] for command, _cwd, _timeout in self.runner.captures if "-Atc" in command]
        self.assertTrue(any("UPDATE account_online_link SET client_id = ''duplicate''" in query for query in queries))
        self.assertTrue(any("0 synchronisation bancaire active" in line for line in logs))
        self.assertTrue(any("Neutralisation terminée et contrôlée." in line for line in logs))
        self.assertTrue(any("Redémarrage du serveur Odoo" in line for line in logs))

    def test_neutralization_returns_the_mode_reported_by_odoo(self):
        for mode in ("native", "partial", None):
            with self.subTest(mode=mode):

                def stream(_command, log=None, mode=mode):
                    if mode:
                        log(f"ODOO_MANAGER_NEUTRALIZATION_MODE={mode}")
                    return 0

                with (
                    patch.object(self.service, "stream", side_effect=stream),
                    patch.object(self.service, "run_postgres_sql"),
                    patch.object(self.service, "verify_database_neutralization"),
                ):
                    self.assertEqual(mode, self.service._execute_database_neutralization("DEMO", "client"))

    def test_neutralization_restart_error_preserves_successful_mode(self):
        for failed_step in ("start_odoo_server", "wait_project_http"):
            with (
                self.subTest(failed_step=failed_step),
                patch.object(self.service, "is_running", return_value=True),
                patch.object(self.service, "wait_for_odoo_container_initialization"),
                patch.object(self.service, "stop_odoo_server"),
                patch.object(self.service, "_execute_database_neutralization", return_value="partial"),
                patch.object(self.service, "start_odoo_server") as start,
                patch.object(self.service, "wait_project_http") as wait,
            ):
                (start if failed_step == "start_odoo_server" else wait).side_effect = RuntimeError("indisponible")
                with self.assertRaises(NeutralizationRestartError) as raised:
                    self.service.run_odoo_neutralize_command("DEMO", "client")
                self.assertEqual("partial", raised.exception.mode)
                self.assertIn("redémarrage", str(raised.exception))

    def test_neutralization_check_fails_while_a_bank_link_is_still_live(self):
        self.runner.statuses = {
            "odoo-DEMO": "running",
            "postgresql-DEMO": "running",
        }
        self.runner.odoo_server_running = False
        self.runner.odoo_port_ready = True
        self.runner.database_query_outputs = {
            "database.is_neutralized": "true|0|0",
            "to_regclass('public.fetchmail_server')": "absent",
            "IS NOT NULL)::int || '|'": "1|1",
            "count(*) FROM account_online_link": "0",
            "count(*) FROM online_bank_statement_provider": "2",
        }
        logs = []

        with self.assertRaisesRegex(RuntimeError, "Synchronisation bancaire encore active : 2 fournisseur"):
            self.service.run_odoo_neutralize_command("DEMO", "PROTEX_20812", log=logs.append)

        self.assertTrue(any("Redémarrage du serveur Odoo" in line for line in logs))

    def test_failed_neutralization_check_still_restarts_odoo(self):
        self.runner.statuses = {
            "odoo-DEMO": "running",
            "postgresql-DEMO": "running",
        }
        self.runner.odoo_server_running = False
        self.runner.odoo_port_ready = True
        self.runner.database_query_outputs = {
            "database.is_neutralized": "true|1|0",
        }
        logs = []

        with self.assertRaisesRegex(RuntimeError, "cron"):
            self.service.run_odoo_neutralize_command(
                "DEMO",
                "PROTEX_20812",
                log=logs.append,
            )

        self.assertTrue(any("Redémarrage du serveur Odoo" in line for line in logs))
        self.assertTrue(any(ODOO_STARTUP_LOG in command[-1] for command, _cwd in self.runner.streams))

    @patch("odoo_manager_core.platform.wsl_execution_path", return_value="/home/demo/Odoo-projects")
    @patch("odoo_manager_core.project_service.platform.system", return_value="Windows")
    def test_wsl_commands_receive_explicit_linux_working_directory(self, _system, _execution_path):
        command = ["wsl.exe", "-d", "Ubuntu", "--exec", "docker", "compose", "ps"]

        prepared, process_cwd = self.service.prepare_command(command, self.root)

        self.assertEqual(
            prepared[:6],
            ["wsl.exe", "-d", "Ubuntu", "--cd", "/home/demo/Odoo-projects", "--exec"],
        )
        self.assertEqual(process_cwd, Path.home())

    @patch("odoo_manager_core.project_service.http.client.HTTPConnection")
    def test_http_probe_uses_loopback_with_traefik_host_header(self, connection_class):
        connection = connection_class.return_value
        connection.getresponse.return_value.status = 303

        status = ProjectService.http_probe_result("http://dev.Caritel_v18.localhost/web/login")[0]

        self.assertEqual(status, 303)
        connection_class.assert_called_once_with("127.0.0.1", None, timeout=10)
        connection.request.assert_called_once_with(
            "GET",
            "/web/login",
            headers={
                "Host": "dev.caritel_v18.localhost",
                "User-Agent": "Odoo-Manager/readiness",
            },
        )

    @patch("odoo_manager_core.project_service.platform.system", return_value="Darwin")
    def test_start_project_recovers_stale_macos_localtime_mount(self, _system):
        self.runner.stream_codes = [0]
        self.runner.compose_container_ids = ["postgres-id", "odoo-id"]
        self.runner.localtime_mounts = {
            "postgres-id": "/etc/localtime",
            "odoo-id": "/etc/localtime",
        }

        self.service.compose_up_project("DEMO", self.project_path, log=lambda _line: None)

        commands = [command for command, _cwd in self.runner.streams]
        self.assertFalse(has_command_tail(commands, ["compose", "up", "-d", "--no-recreate"]))
        self.assertTrue(has_command_tail(commands, ["compose", "up", "-d", "--force-recreate"]))

    @patch("odoo_manager_core.project_service.platform.system", return_value="Linux")
    def test_start_project_does_not_recreate_after_unrelated_compose_failure(self, _system):
        self.runner.stream_codes = [1]

        with self.assertRaisesRegex(RuntimeError, "données ont été conservées"):
            self.service.compose_up_project("DEMO", self.project_path, log=lambda _line: None)

        commands = [command for command, _cwd in self.runner.streams]
        self.assertFalse(any("--force-recreate" in command for command in commands))

    @patch("odoo_manager_core.project_service.platform.system", return_value="Linux")
    def test_start_project_names_the_image_missing_from_the_registry(self, _system):
        self.runner.stream_codes = [1]
        self.runner.compose_up_output = [
            " Image sudokeys/docker-odoo-local:20.0 Error manifest for sudokeys/docker-odoo-local:20.0 "
            "not found: manifest unknown: manifest unknown",
            "Error response from daemon: manifest for sudokeys/docker-odoo-local:20.0 not found: "
            "manifest unknown: manifest unknown",
        ]

        with self.assertRaises(RuntimeError) as raised:
            self.service.compose_up_project("DEMO", self.project_path, log=lambda _line: None)

        self.assertEqual(
            str(raised.exception),
            "Image Docker introuvable sur le registre : sudokeys/docker-odoo-local:20.0. "
            "Elle n'est pas (encore) publiée ; le projet démarrera une fois l'image disponible.",
        )

    def test_missing_image_pattern_reads_both_docker_wordings(self):
        from odoo_manager_core.project_service import MISSING_IMAGE_RE

        self.assertEqual(
            MISSING_IMAGE_RE.findall("pull access denied for sudokeys/unknown, repository does not exist"),
            ["sudokeys/unknown"],
        )
        self.assertEqual(MISSING_IMAGE_RE.findall("Error response from daemon: network not found"), [])

    @patch("odoo_manager_core.project_service.platform.system", return_value="Linux")
    def test_start_project_recovers_containers_attached_to_deleted_network(self, _system):
        stale_network_id = "7b0c5d442968cc9b1ad34b9442c0f1c0c0b0d61dffbc0c0808261b30aa394c14"
        self.runner.stream_codes = [0]
        self.runner.compose_container_ids = ["postgres-id", "odoo-id"]
        self.runner.container_networks = {
            "postgres-id": {"traefik-local": stale_network_id},
            "odoo-id": {"traefik-local": stale_network_id},
        }
        self.runner.missing_networks = {stale_network_id}

        logs = []
        self.service.compose_up_project("DEMO", self.project_path, log=logs.append)

        commands = [command for command, _cwd in self.runner.streams]
        self.assertFalse(has_command_tail(commands, ["compose", "up", "-d", "--no-recreate"]))
        self.assertTrue(has_command_tail(commands, ["compose", "up", "-d", "--force-recreate"]))
        self.assertTrue(any("Ancien réseau Docker supprimé" in line for line in logs))

    @patch("odoo_manager_core.project_service.platform.system", return_value="Linux")
    def test_start_project_recreates_containers_after_the_project_folder_moved(self, _system):
        self.runner.compose_container_ids = ["postgres-id", "odoo-id"]
        self.runner.container_working_dirs = {"postgres-id": "/old/place/DEMO", "odoo-id": str(self.project_path)}

        logs = []
        self.service.compose_up_project("DEMO", self.project_path, log=logs.append)

        commands = [command for command, _cwd in self.runner.streams]
        self.assertFalse(has_command_tail(commands, ["compose", "up", "-d", "--no-recreate"]))
        self.assertTrue(has_command_tail(commands, ["compose", "up", "-d", "--force-recreate"]))
        self.assertTrue(any("/old/place/DEMO" in line for line in logs))

    @patch("odoo_manager_core.project_service.platform.system", return_value="Linux")
    def test_deleted_network_empty_json_output_is_treated_as_missing(self, _system):
        stale_network_id = "7b0c5d442968cc9b1ad34b9442c0f1c0c0b0d61dffbc0c0808261b30aa394c14"
        self.runner.compose_container_ids = ["postgres-id"]
        self.runner.container_networks = {
            "postgres-id": {"traefik-local": stale_network_id},
        }
        self.runner.missing_networks = {stale_network_id}
        self.runner.missing_network_outputs = {stale_network_id: "[]"}

        self.assertEqual(
            self.service.stale_container_networks(self.project_path),
            [("postgres-id", "traefik-local", stale_network_id)],
        )

    @patch("odoo_manager_core.project_service.platform.system", return_value="Linux")
    def test_start_project_recovers_network_deleted_during_compose_up(self, _system):
        stale_network_id = "7b0c5d442968cc9b1ad34b9442c0f1c0c0b0d61dffbc0c0808261b30aa394c14"
        self.runner.stream_codes = [1, 0]
        self.runner.compose_container_ids = ["postgres-id", "odoo-id"]
        self.runner.container_networks = {
            "postgres-id": {"traefik-local": stale_network_id},
            "odoo-id": {"traefik-local": stale_network_id},
        }
        self.runner.networks_missing_after_stream = {stale_network_id}

        self.service.compose_up_project("DEMO", self.project_path, log=lambda _line: None)

        commands = [command for command, _cwd in self.runner.streams]
        self.assertTrue(has_command_tail(commands, ["compose", "up", "-d", "--no-recreate"]))
        self.assertTrue(has_command_tail(commands, ["compose", "up", "-d", "--force-recreate"]))

    @patch("odoo_manager_core.project_service.platform.system", return_value="Linux")
    def test_deleted_network_recovery_is_not_skipped_when_odoo_is_still_running(self, _system):
        stale_network_id = "7b0c5d442968cc9b1ad34b9442c0f1c0c0b0d61dffbc0c0808261b30aa394c14"
        self.runner.stream_codes = [0]
        self.runner.statuses = {"odoo-DEMO": "running"}
        self.runner.compose_container_ids = ["postgres-id", "odoo-id"]
        self.runner.container_networks = {
            "postgres-id": {"traefik-local": stale_network_id},
            "odoo-id": {"traefik-local": stale_network_id},
        }
        self.runner.missing_networks = {stale_network_id}

        self.service.compose_up_project("DEMO", self.project_path, log=lambda _line: None)

        commands = [command for command, _cwd in self.runner.streams]
        self.assertTrue(has_command_tail(commands, ["compose", "up", "-d", "--force-recreate"]))

    @patch("odoo_manager_core.project_service.platform.system", return_value="Linux")
    def test_start_project_does_not_recreate_when_container_network_still_exists(self, _system):
        network_id = "6654d1b678b2d875eba39291d607c4709910ad8731452594a54829650fb05fcc"
        self.runner.stream_codes = [1]
        self.runner.compose_container_ids = ["postgres-id", "odoo-id"]
        self.runner.container_networks = {
            "postgres-id": {"traefik-local": network_id},
            "odoo-id": {"traefik-local": network_id},
        }

        with self.assertRaisesRegex(RuntimeError, "données ont été conservées"):
            self.service.compose_up_project("DEMO", self.project_path, log=lambda _line: None)

        commands = [command for command, _cwd in self.runner.streams]
        self.assertFalse(any("--force-recreate" in command for command in commands))

    def test_update_project_pulls_git_and_compose(self):
        (self.project_path / ".git").mkdir()

        self.service.update_project("DEMO", log=lambda _line: None)

        commands = [command for command, _cwd in self.runner.streams]
        self.assertTrue(
            any(Path(command[0]).stem.lower() == "git" and command[1:] == ["pull", "--ff-only"] for command in commands)
        )
        self.assertTrue(has_command_tail(commands, ["compose", "pull"]))
        # Après le pull, les conteneurs dont l'image a changé doivent être recréés pour l'utiliser.
        self.assertTrue(has_command_tail(commands, ["compose", "up", "-d"]))
        self.assertFalse(has_command_tail(commands, ["compose", "up", "-d", "--no-recreate"]))

    def test_start_and_update_bring_databases_in_line_with_the_text_sorting_of_the_postgres_image(self):
        self.runner.statuses = {"odoo-DEMO": "running", "postgresql-DEMO": "running"}
        for action in (self.service.start_project, self.service.update_project):
            with self.subTest(action=action.__name__):
                self.runner.captures = []
                self.runner.database_query_outputs[COLLATION_MISMATCH_SQL] = "postgres"

                action("DEMO", log=lambda _line: None)

                self.assertTrue(
                    any(
                        'ALTER DATABASE "postgres" REFRESH COLLATION VERSION' in command
                        for command, _cwd, _timeout in self.runner.captures
                    )
                )

    def test_update_project_restarts_odoo_when_the_new_image_recreated_its_container(self):
        # Avant : serveur Odoo actif ; après la recréation sur la nouvelle image : plus de serveur.
        self.runner.odoo_states = ["running", "exited:1"]

        with (
            patch.object(self.service, "wait_for_container") as wait_container,
            patch.object(self.service, "wait_for_odoo_container_initialization"),
            patch.object(self.service, "start_odoo_server") as start_server,
            patch.object(self.service, "wait_project_http"),
        ):
            self.service.update_project("DEMO", log=lambda _line: None)

        wait_container.assert_called_once()
        start_server.assert_called_once_with("DEMO", log=ANY)

    def test_update_project_leaves_a_stopped_odoo_stopped(self):
        self.runner.odoo_states = ["exited:0"]

        with patch.object(self.service, "start_odoo_server") as start_server:
            self.service.update_project("DEMO", log=lambda _line: None)

        start_server.assert_not_called()

    def write_sudokeys_compose(self):
        (self.project_path / "compose.yml").write_text(
            "services:\n  odoo-DEMO:\n    image: sudokeys/docker-odoo-local:15.0\n", encoding="utf-8"
        )

    def test_python_version_is_built_then_written_beside_the_compose_file(self):
        self.write_sudokeys_compose()

        self.service.set_python_version("DEMO", "3.10", log=lambda _line: None)

        commands = [command for command, _cwd in self.runner.streams]
        build = next(command for command in commands if "build" in command)
        self.assertIn("BASE_IMAGE=sudokeys/docker-odoo-local:15.0", build)
        self.assertIn("sdk-local-manager/docker-odoo-local:15.0-py3.10", build)
        override = (self.project_path / "compose.override.yml").read_text(encoding="utf-8")
        self.assertIn("image: sdk-local-manager/docker-odoo-local:15.0-py3.10", override)
        self.assertIn("pull_policy: never", override)
        self.assertEqual(self.service.project_python_version("DEMO"), "3.10")
        # Le conteneur Odoo est recréé sur la nouvelle image.
        self.assertTrue(has_command_tail(commands, ["compose", "up", "-d"]))

    def test_python_version_build_failure_leaves_the_project_unchanged(self):
        self.write_sudokeys_compose()
        self.runner.stream_codes = [1]

        with self.assertRaisesRegex(RuntimeError, "garde sa version actuelle"):
            self.service.set_python_version("DEMO", "3.10", log=lambda _line: None)

        self.assertFalse((self.project_path / "compose.override.yml").exists())
        self.assertEqual(self.service.project_python_version("DEMO"), "")

    def test_python_version_back_to_the_image_removes_the_override(self):
        self.write_sudokeys_compose()
        self.service.set_python_version("DEMO", "3.10", log=lambda _line: None)

        self.service.set_python_version("DEMO", "", log=lambda _line: None)

        self.assertFalse((self.project_path / "compose.override.yml").exists())

    def test_python_version_never_replaces_a_hand_written_override(self):
        self.write_sudokeys_compose()
        (self.project_path / "compose.override.yml").write_text("services: {}\n", encoding="utf-8")

        with self.assertRaisesRegex(RuntimeError, "écrit à la main"):
            self.service.set_python_version("DEMO", "3.10", log=lambda _line: None)

    def test_python_version_rejects_versions_that_are_not_offered(self):
        with self.assertRaises(ValueError):
            self.service.set_python_version("DEMO", "2.7", log=lambda _line: None)

    def test_start_rebuilds_the_python_image_when_docker_lost_it(self):
        self.write_sudokeys_compose()
        self.service.set_python_version("DEMO", "3.10", log=lambda _line: None)
        self.runner.streams = []
        original_capture = self.runner.capture

        def capture(command, cwd=None, timeout=10):
            if command[1:3] == ["image", "inspect"]:
                return 1, "No such image"
            return original_capture(command, cwd=cwd, timeout=timeout)

        self.runner.capture = capture
        self.service.compose_up_project("DEMO", self.project_path, log=lambda _line: None)

        self.assertTrue(any("build" in command for command, _cwd in self.runner.streams))

    def test_python_image_context_installs_from_odoo_requirements(self):
        self.write_sudokeys_compose()
        requirements = self.project_path / "odoo" / "odoo" / "requirements.txt"
        requirements.parent.mkdir(parents=True)
        requirements.write_text("Werkzeug==2.0.2 ; python_version > '3.9'\n", encoding="utf-8")

        self.service.set_python_version("DEMO", "3.10", log=lambda _line: None)

        context = self.service.workspace / ".odoo_manager_runtime" / "python-image"
        # Le script tourne dans l'image : ici on vérifie seulement qu'il est livré et valide.
        compile((context / "install.py").read_text(encoding="utf-8"), "install.py", "exec")
        self.assertEqual((context / "odoo-requirements.txt").read_text(encoding="utf-8"), requirements.read_text())
        self.assertIn("setuptools<58", (context / "build-constraints.txt").read_text(encoding="utf-8"))
        dockerfile = (context / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("install.py /tmp/python-image/odoo-requirements.txt", dockerfile)

    def test_update_all_projects_uses_workspace_projects(self):
        other = self.root / "OTHER"
        other.mkdir()
        (other / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")

        self.service.update_all_projects(log=lambda _line: None)

        compose_cwds = [cwd.name for command, cwd in self.runner.streams if command[-2:] == ["compose", "pull"]]
        self.assertEqual(compose_cwds, ["DEMO", "OTHER"])

    def test_list_projects_ignores_inaccessible_compose_files(self):
        inaccessible = self.root / "restricted"
        inaccessible.mkdir()
        protected_compose = inaccessible / "docker-compose.yml"
        original_exists = Path.exists

        def exists(path):
            if path == protected_compose:
                raise PermissionError(5, "Access is denied", str(path))
            return original_exists(path)

        with patch.object(Path, "exists", autospec=True, side_effect=exists):
            projects = self.service.list_projects()

        self.assertEqual(projects, ["DEMO"])

    def test_install_traefik_updates_repository_and_starts_compose_without_shell(self):
        tools = self.root / "docker-local-tools"
        traefik = tools / "traefik"
        (tools / ".git").mkdir(parents=True)
        traefik.mkdir()
        (traefik / "compose.yml").write_text("services: {}\n", encoding="utf-8")
        service = ProjectService(self.settings, self.root, traefik_dir=traefik, runner=self.runner)

        service.install_traefik("ssh://git@example.invalid/tools.git", log=lambda _line: None)

        commands = [command for command, _cwd in self.runner.streams]
        self.assertTrue(
            any(Path(command[0]).stem.lower() == "git" and command[1:] == ["pull", "--ff-only"] for command in commands)
        )
        self.assertTrue(has_command_tail(commands, ["compose", "up", "-d"]))
        self.assertFalse(any(command[0] == "sh" for command in commands))

    def test_install_traefik_clones_missing_repository_atomically(self):
        class CloneRunner(FakeRunner):
            def stream(self, command, cwd=None, log=None):
                code = super().stream(command, cwd=cwd, log=log)
                if len(command) >= 4 and command[1] == "clone":
                    destination = Path(command[-1])
                    (destination / ".git").mkdir(parents=True)
                    (destination / "traefik").mkdir()
                    (destination / "traefik" / "compose.yml").write_text("services: {}\n", encoding="utf-8")
                return code

        runner = CloneRunner()
        traefik = self.root / "docker-local-tools" / "traefik"
        service = ProjectService(self.settings, self.root, traefik_dir=traefik, runner=runner)

        service.install_traefik("ssh://git@example.invalid/tools.git", log=lambda _line: None)

        self.assertTrue((traefik / "compose.yml").is_file())
        commands = [command for command, _cwd in runner.streams]
        self.assertTrue(any(len(command) >= 4 and command[1] == "clone" for command in commands))
        self.assertTrue(has_command_tail(commands, ["compose", "up", "-d"]))

    @patch("odoo_manager_core.project_service.find_wsl_executable_distribution", return_value="Ubuntu-24.04")
    @patch("odoo_manager_core.project_service.host_executable_available", return_value=False)
    @patch("odoo_manager_core.project_service.platform.system", return_value="Windows")
    @patch("odoo_manager_core.platform.wsl_execution_path", return_value="/mnt/c/docker-local-tools")
    def test_traefik_install_uses_git_from_detected_wsl_distribution(self, _path, _system, _native, _wsl):
        tools = self.root / "docker-local-tools"
        traefik = tools / "traefik"
        (tools / ".git").mkdir(parents=True)
        traefik.mkdir()
        (traefik / "compose.yml").write_text("services: {}\n", encoding="utf-8")
        service = ProjectService(self.settings, self.root, traefik_dir=traefik, runner=self.runner)

        service.install_traefik("ssh://git@example.invalid/tools.git", log=lambda _line: None)

        git_command = next(command for command, _cwd in self.runner.streams if "git" in command)
        self.assertEqual(git_command[:3], ["wsl.exe", "-d", "Ubuntu-24.04"])
        self.assertEqual(git_command[-4:], ["--exec", "git", "pull", "--ff-only"])

    def test_missing_python_package_is_appended_to_a_new_requirements_file(self):
        self.service.record_python_requirement("DEMO", "svglib", log=lambda _line: None)

        requirements = self.project_path / "init" / "requirements_pip.txt"
        self.assertEqual("svglib\n", requirements.read_text(encoding="utf-8"))

    def test_missing_python_package_is_appended_without_a_blank_line(self):
        requirements = self.project_path / "init" / "requirements_pip.txt"
        requirements.parent.mkdir(parents=True)
        requirements.write_text("phonenumbers\n", encoding="utf-8")

        self.service.record_python_requirement("DEMO", "svglib", log=lambda _line: None)

        self.assertEqual("phonenumbers\nsvglib\n", requirements.read_text(encoding="utf-8"))

    def test_project_pip_requirements_are_copied_into_the_container_wherever_they_are_mounted(self):
        # sudokeys_v19 monte le fichier sur /conf, les projets récents sur /home/odoo/srv/conf.
        requirements = self.project_path / "init" / "requirements_pip.txt"
        requirements.parent.mkdir(parents=True)
        requirements.write_text("svglib\n", encoding="utf-8")

        self.service.install_project_pip_requirements("DEMO", log=lambda _line: None)

        (copy, _cwd), (install, _cwd) = self.runner.streams[-2:]
        self.assertEqual(["cp", str(requirements), "odoo-DEMO:/tmp/odoo-manager-requirements_pip.txt"], copy[1:])
        self.assertEqual(["pip", "install", "-r", "/tmp/odoo-manager-requirements_pip.txt"], install[-4:])

    def test_project_without_python_requirements_runs_nothing(self):
        requirements = self.project_path / "init" / "requirements_pip.txt"
        requirements.parent.mkdir(parents=True)
        requirements.write_text("# aucun paquet\n\n", encoding="utf-8")

        self.service.install_project_pip_requirements("DEMO", log=lambda _line: None)

        self.assertFalse(self.runner.streams)

    def test_useless_google_line_is_dropped_before_installing(self):
        # Écrite par d'anciennes versions pour « No module named 'google' » : ce paquet ne sert jamais.
        requirements = self.project_path / "init" / "requirements_pip.txt"
        requirements.parent.mkdir(parents=True)
        # « External » : lu dans le message d'Odoo 18 « External dependency fsspec… not installed ».
        requirements.write_text("google\n# outils\nExternal\ngoogle-genai\n", encoding="utf-8")

        self.service.install_project_pip_requirements("DEMO", log=lambda _line: None)

        self.assertEqual("# outils\ngoogle-genai\n", requirements.read_text(encoding="utf-8"))

    def test_settings_requirements_are_saved_then_installed_in_the_running_container(self):
        self.runner.statuses = {"odoo-DEMO": "running"}

        self.service.set_project_pip_requirements("DEMO", "google-genai\r\npandas<2\n\n", log=lambda _line: None)

        requirements = self.project_path / "init" / "requirements_pip.txt"
        self.assertEqual("google-genai\npandas<2\n", requirements.read_text(encoding="utf-8"))
        self.assertEqual(self.service.project_pip_requirements("DEMO"), "google-genai\npandas<2\n")
        install, _cwd = self.runner.streams[-1]
        self.assertEqual(["pip", "install", "-r", "/tmp/odoo-manager-requirements_pip.txt"], install[-4:])

    def test_settings_requirements_of_a_stopped_project_wait_for_its_next_start(self):
        self.runner.statuses = {"odoo-DEMO": "exited"}

        self.service.set_project_pip_requirements("DEMO", "svglib\n", log=lambda _line: None)

        self.assertEqual("svglib\n", (self.project_path / "init" / "requirements_pip.txt").read_text())
        self.assertFalse(self.runner.streams)

    def test_settings_requirements_refuse_the_useless_google_package(self):
        with self.assertRaisesRegex(ValueError, "Ligne 2 .*google-genai"):
            self.service.set_project_pip_requirements("DEMO", "svglib\ngoogle==3.0.0\n", log=lambda _line: None)

        self.assertFalse((self.project_path / "init" / "requirements_pip.txt").exists())

    def test_settings_requirements_that_pip_refuses_restore_the_previous_list(self):
        requirements = self.project_path / "init" / "requirements_pip.txt"
        requirements.parent.mkdir(parents=True)
        requirements.write_text("svglib\n", encoding="utf-8")
        self.runner.statuses = {"odoo-DEMO": "running"}
        self.runner.stream_codes = [0, 1]  # copie dans le conteneur, puis pip

        with self.assertRaisesRegex(RuntimeError, "ancienne liste est remise"):
            self.service.set_project_pip_requirements("DEMO", "svglib==999\n", log=lambda _line: None)

        self.assertEqual("svglib\n", requirements.read_text(encoding="utf-8"))

    def test_python_package_that_does_not_load_falls_back_to_an_older_series(self):
        # pyairtable 3.5.0 se déclare compatible Python 3.8 mais importe typing.TypeAlias (3.10).
        requirements = self.project_path / "init" / "requirements_pip.txt"
        requirements.parent.mkdir(parents=True)
        requirements.write_text("astor\npyairtable\n", encoding="utf-8")
        checks = [(1, "ImportError: cannot import name 'TypeAlias' from 'typing'\nVERSION=3.5.0"), (0, "")]
        capture = self.runner.capture
        self.runner.capture = lambda command, cwd=None, timeout=10: (
            checks.pop(0) if any("import_module" in part for part in command) else capture(command, cwd, timeout)
        )

        self.service.install_python_package("DEMO", "pyairtable", log=lambda _line: None, import_name="pyairtable")

        self.assertEqual(["pyairtable", "pyairtable<3"], [command[-1] for command, _cwd in self.runner.streams])
        self.assertEqual("astor\npyairtable<3\n", requirements.read_text(encoding="utf-8"))
        self.assertFalse(checks)

    def test_remaining_external_access_is_listed_without_being_erased(self):
        answers = {
            database_restore.REMAINING_EXTERNAL_ACCESS_SQL: ["res_company|fr_chorus_api_password|1"],
            database_restore.REMAINING_EXTERNAL_PARAMETERS_SQL: ["microsoft_calendar_client_secret"],
        }
        lines = []
        with patch.object(self.service, "_postgres_lines", side_effect=lambda _p, _d, query, timeout=30: answers[query]):
            self.service.report_remaining_external_access("DEMO", "db", ["sale_shopify"], log=lines.append)

        text = "\n".join(lines)
        self.assertIn("sale_shopify", text)
        self.assertIn("res_company.fr_chorus_api_password : 1 fiche(s)", text)
        self.assertIn("paramètre système microsoft_calendar_client_secret", text)

    def test_nothing_left_to_cut_says_so(self):
        lines = []
        with patch.object(self.service, "_postgres_lines", return_value=[]):
            self.service.report_remaining_external_access("DEMO", "db", log=lines.append)

        self.assertEqual(["- Aucun jeton, clé ou mot de passe d'un service extérieur repéré dans la base"], lines)

    def test_refused_version_is_replaced_and_noted_with_its_constraint(self):
        requirements = self.project_path / "init" / "requirements_pip.txt"
        requirements.parent.mkdir(parents=True)
        requirements.write_text("authlib\n", encoding="utf-8")
        checked = []
        capture = self.runner.capture
        self.runner.capture = lambda command, cwd=None, timeout=10: (
            checked.append(command[-1]) or (0, "")
            if any("import_module" in part for part in command)
            else capture(command, cwd, timeout)
        )

        self.service.install_python_package(
            "DEMO", "authlib>=1.6.12,<1.7.0", log=lambda _line: None, import_name="authlib"
        )

        self.assertEqual(["authlib>=1.6.12,<1.7.0"], [command[-1] for command, _cwd in self.runner.streams])
        self.assertEqual(["authlib"], checked)
        self.assertEqual("authlib>=1.6.12,<1.7.0\n", requirements.read_text(encoding="utf-8"))

    def test_python_package_that_never_loads_is_reported(self):
        self.runner.capture = lambda command, cwd=None, timeout=10: (1, "ImportError: libfoo.so\nVERSION=0.1.0")

        with self.assertRaisesRegex(RuntimeError, "ne se charge pas"):
            self.service.install_python_package("DEMO", "foo", log=lambda _line: None, import_name="foo")

        self.assertFalse((self.project_path / "init" / "requirements_pip.txt").exists())

    def test_package_without_any_version_for_this_python_says_so(self):
        output = [
            "ERROR: Could not find a version that satisfies the requirement google-genai (from versions: none)",
            "ERROR: No matching distribution found for google-genai",
            "Python 3.8.10",
        ]

        def stream(command, cwd=None, log=None):
            for line in output:
                log(line)
            return 1

        with patch.object(self.service, "stream", side_effect=stream):
            with self.assertRaisesRegex(RuntimeError, "ne fonctionne avec Python 3.8"):
                self.service.install_python_package("DEMO", "google-genai", log=lambda _line: None)
            output.insert(0, "WARNING: Retrying (Retry(total=4)) after connection broken by NewConnectionError")
            with self.assertRaisesRegex(RuntimeError, "réseau"):
                self.service.install_python_package("DEMO", "google-genai", log=lambda _line: None)

    def test_package_that_breaks_odoo_gets_the_version_odoo_plans(self):
        # google-genai monte cryptography en 51 : pyOpenSSL 19 ne se charge plus, Odoo prévoit 24.1.0.
        checks = [
            (1, "ERROR=AttributeError: module 'lib' has no attribute 'GEN_EMAIL'\nPIN=pyopenssl==24.1.0"),
            (1, "ERROR=ModuleNotFoundError: No module named 'x509'\nPIN=urllib3==2.0.7"),
            (0, ""),
        ]
        capture = self.runner.capture
        self.runner.capture = lambda command, cwd=None, timeout=10: (
            checks.pop(0) if any("odoo.addons.base" in part for part in command) else capture(command, cwd, timeout)
        )

        self.service.install_python_package("DEMO", "google-genai", log=lambda _line: None)

        self.assertEqual(
            ["google-genai", "pyopenssl==24.1.0", "urllib3==2.0.7"],
            [command[-1] for command, _cwd in self.runner.streams],
        )
        requirements = (self.project_path / "init" / "requirements_pip.txt").read_text(encoding="utf-8")
        self.assertEqual("pyopenssl==24.1.0\nurllib3==2.0.7\ngoogle-genai\n", requirements)

    def test_odoo_broken_without_planned_version_is_reported(self):
        capture = self.runner.capture
        self.runner.capture = lambda command, cwd=None, timeout=10: (
            (1, "ERROR=ImportError: libfoo.so")
            if any("odoo.addons.base" in part for part in command)
            else capture(command, cwd, timeout)
        )

        with self.assertRaisesRegex(RuntimeError, "Odoo ne se charge plus .*libfoo"):
            self.service.repair_odoo_python_packages("DEMO", log=lambda _line: None)

    def test_odoo_base_check_finds_the_planned_version_of_the_failing_package(self):
        # Le script tourne vraiment : un faux paquet « odoo » dont base importe un paquet cassé.
        root = self.project_path / "check"
        site = root / "lib" / "site-packages"
        (root / "odoo" / "addons" / "base").mkdir(parents=True)
        (root / "odoo" / "__init__.py").write_text("", encoding="utf-8")
        (root / "odoo" / "addons" / "__init__.py").write_text("", encoding="utf-8")
        (root / "odoo" / "addons" / "base" / "__init__.py").write_text("import brokenpkg\n", encoding="utf-8")
        (root / "requirements.txt").write_text(
            "brokenpkg==1.0 ; python_version < '3.12'\nbrokenpkg==2.0 ; python_version >= '3.12'\n", encoding="utf-8"
        )
        (site / "brokenpkg").mkdir(parents=True)
        (site / "brokenpkg" / "__init__.py").write_text("raise AttributeError('GEN_EMAIL')\n", encoding="utf-8")
        info = site / "brokenpkg-1.0.dist-info"
        info.mkdir()
        (info / "METADATA").write_text("Name: brokenpkg\nVersion: 1.0\n", encoding="utf-8")
        (info / "top_level.txt").write_text("brokenpkg\n", encoding="utf-8")

        result = subprocess.run(
            [sys.executable, "-I", "-c", f"import sys; sys.path[:0] = [{str(root)!r}, {str(site)!r}]; exec(sys.argv[1])",
             project_service.ODOO_BASE_CHECK_SCRIPT],
            capture_output=True, text=True, timeout=60,
        )

        self.assertEqual(1, result.returncode, result.stderr)
        self.assertIn("ERROR=AttributeError: GEN_EMAIL", result.stdout)
        self.assertIn("PIN=brokenpkg==2.0", result.stdout)

    def test_login_page_missing_inside_the_container_is_a_failure(self):
        self.runner.capture = lambda command, cwd=None, timeout=10: (1, "HTTP 404")

        with self.assertRaises(project_service.OdooPagesMissing):
            self.service.wait_odoo_http("odoo-DEMO", log=lambda _line: None, sleep=lambda _seconds: None)

    def test_older_version_bound_drops_the_current_series(self):
        self.assertEqual("3", older_version_bound("3.5.0"))
        self.assertEqual("0.8", older_version_bound("0.8.1"))
        self.assertEqual("", older_version_bound("0.0.4"))
        self.assertEqual("", older_version_bound(""))

    def test_already_listed_python_package_is_not_duplicated(self):
        requirements = self.project_path / "init" / "requirements_pip.txt"
        requirements.parent.mkdir(parents=True)
        requirements.write_text("svglib\n", encoding="utf-8")

        self.service.record_python_requirement("DEMO", "svglib", log=lambda _line: None)

        self.assertEqual("svglib\n", requirements.read_text(encoding="utf-8"))

    def test_missing_postgres_extension_is_created_through_the_postgres_role(self):
        self.service.create_postgres_extension("DEMO", "test_compare", "vector", log=lambda _line: None)

        command, _cwd, _timeout = self.runner.captures[-1]
        self.assertEqual(command[1], "exec")
        self.assertIn("postgresql-DEMO", command)
        self.assertIn("postgres", command)
        self.assertIn("test_compare", command)
        self.assertIn('CREATE EXTENSION IF NOT EXISTS "vector";', command)

    def test_postgres_extension_creation_failure_is_reported(self):
        def capture(command, cwd=None, timeout=10):
            self.runner.captures.append((list(command), cwd, timeout))
            if "psql" in command:
                return 1, "permission denied"
            return 0, ""

        with patch.object(self.service, "capture", side_effect=capture):
            with self.assertRaisesRegex(RuntimeError, "vector"):
                self.service.create_postgres_extension("DEMO", "test_compare", "vector", log=lambda _line: None)

    def test_postgres_extension_name_is_validated(self):
        with self.assertRaises(ValueError):
            self.service.create_postgres_extension("DEMO", "test_compare", "vector; DROP TABLE x", log=lambda _l: None)

        self.assertEqual([], self.runner.captures)

    POSTGRES_16_COMPOSE = (
        "services:\n"
        "  postgresql-DEMO:\n"
        "    # Build information\n"
        "    container_name: postgresql-DEMO\n"
        "    image: postgres:16\n"
        "    shm_size: 256m\n"
        "  odoo-DEMO:\n"
        "    image: sudokeys/docker-odoo-local:19.0\n"
    )
    PGVECTOR_UNAVAILABLE = (
        'ERROR:  extension "vector" is not available\n'
        'DETAIL:  Could not open extension control file "/usr/share/postgresql/16/extension/vector.control": '
        "No such file or directory.\n"
    )

    def capture_extension_attempts(self, outputs):
        attempts = []

        def capture(command, cwd=None, timeout=10, **_kwargs):
            if any("CREATE EXTENSION" in argument for argument in command):
                attempts.append(list(command))
                return outputs[min(len(attempts), len(outputs)) - 1]
            return self.runner.capture(command, cwd, timeout)

        return attempts, patch.object(self.service, "capture", side_effect=capture)

    def test_missing_pgvector_switches_postgres_to_the_pgvector_image_then_creates_the_extension(self):
        compose = self.project_path / "compose.yml"
        compose.write_text(self.POSTGRES_16_COMPOSE, encoding="utf-8")
        attempts, capture = self.capture_extension_attempts([(1, self.PGVECTOR_UNAVAILABLE), (0, "CREATE EXTENSION")])

        with capture, patch.object(self.service, "wait_for_postgres") as wait_for_postgres:
            self.service.create_postgres_extension("DEMO", "test_compare", "vector", log=lambda _line: None)

        self.assertEqual(2, len(attempts))
        content = compose.read_text(encoding="utf-8")
        self.assertIn("    image: pgvector/pgvector:pg16\n", content)
        self.assertIn("    image: sudokeys/docker-odoo-local:19.0\n", content)
        commands = [command for command, _cwd in self.runner.streams]
        # Seul PostgreSQL est recréé : le conteneur Odoo et son serveur restent en place.
        self.assertTrue(has_command_tail(commands, ["compose", "up", "-d", "--no-deps", "postgresql-DEMO"]))
        wait_for_postgres.assert_called_once_with("DEMO", log=ANY)
        # L'image pgvector peut reposer sur un autre Debian : le tri du texte des bases est vérifié.
        self.assertTrue(any(COLLATION_MISMATCH_SQL in command for command, _cwd, _timeout in self.runner.captures))
        backups = list(self.project_path.glob("compose.yml.pgvector.bak.*"))
        self.assertEqual([self.POSTGRES_16_COMPOSE], [backup.read_text(encoding="utf-8") for backup in backups])

    def test_failed_pgvector_container_recreation_restores_the_compose(self):
        compose = self.project_path / "compose.yml"
        compose.write_text(self.POSTGRES_16_COMPOSE, encoding="utf-8")
        self.runner.stream_codes = [1]
        _attempts, capture = self.capture_extension_attempts([(1, self.PGVECTOR_UNAVAILABLE)])

        with capture, self.assertRaisesRegex(RuntimeError, "pgvector/pgvector:pg16"):
            self.service.create_postgres_extension("DEMO", "test_compare", "vector", log=lambda _line: None)

        self.assertEqual(self.POSTGRES_16_COMPOSE, compose.read_text(encoding="utf-8"))

    def test_missing_pgvector_with_an_unrecognized_image_asks_to_change_it(self):
        compose = self.project_path / "compose.yml"
        custom = self.POSTGRES_16_COMPOSE.replace("postgres:16", "postgres:16-alpine")
        compose.write_text(custom, encoding="utf-8")
        attempts, capture = self.capture_extension_attempts([(1, self.PGVECTOR_UNAVAILABLE)])

        with capture, self.assertRaises(RuntimeError) as raised:
            self.service.create_postgres_extension("DEMO", "test_compare", "vector", log=lambda _line: None)

        self.assertEqual(PGVECTOR_IMAGE_REQUIRED_MESSAGE, str(raised.exception))
        self.assertEqual(1, len(attempts))
        self.assertEqual(custom, compose.read_text(encoding="utf-8"))
        self.assertEqual([], self.runner.streams)

    def test_pgvector_image_keeps_quotes_and_comments_of_the_compose_line(self):
        content = 'services:\n  db:\n    image: "postgres:14"  # base\n'

        updated, image, service = use_pgvector_postgres_image(content)

        self.assertEqual('services:\n  db:\n    image: "pgvector/pgvector:pg14"  # base\n', updated)
        self.assertEqual(("pgvector/pgvector:pg14", "db"), (image, service))

    def test_pgvector_image_is_not_guessed_for_other_postgres_images(self):
        for image in ("postgres:16-alpine", "postgres:16.4", "postgres:10", "pgvector/pgvector:pg16"):
            with self.subTest(image=image):
                content = f"services:\n  db:\n    image: {image}\n"
                self.assertEqual((content, "", ""), use_pgvector_postgres_image(content))

    def test_pgvector_is_trusted_through_root_in_the_postgres_container(self):
        def capture(command, cwd=None, timeout=10):
            self.runner.captures.append((list(command), cwd, timeout))
            return 0, "changed\n"

        logs = []
        with patch.object(self.service, "capture", side_effect=capture):
            changed = self.service.trust_pgvector_extension("DEMO", log=logs.append)

        self.assertTrue(changed)
        command = self.runner.captures[-1][0]
        self.assertEqual(["exec", "-u", "root", "postgresql-DEMO", "sh", "-c"], command[1:7])
        self.assertIn("trusted = true", command[-1])
        self.assertTrue(any("pgvector" in line for line in logs))

    def test_pgvector_trust_is_silent_when_already_done_or_not_applicable(self):
        # 0 sans « changed » : déjà fait ; 3 : PostgreSQL trop ancien ; 4 : image sans pgvector.
        for code in (0, 3, 4):
            with self.subTest(code=code):
                logs = []
                with patch.object(self.service, "capture", return_value=(code, "")):
                    self.assertFalse(self.service.trust_pgvector_extension("DEMO", log=logs.append))
                self.assertEqual([], logs)

    def test_pgvector_trust_failure_is_reported_without_stopping_the_action(self):
        logs = []
        with patch.object(self.service, "capture", return_value=(1, "No such container: postgresql-DEMO")):
            self.assertFalse(self.service.trust_pgvector_extension("DEMO", log=logs.append))

        self.assertTrue(any("No such container" in line for line in logs))

    def test_databases_sorted_with_another_system_library_get_their_indexes_rebuilt(self):
        commands = []

        def capture(command, cwd=None, timeout=10, **_kwargs):
            command = list(command)
            commands.append(command)
            return (0, "postgres\ntemplate1") if "-Atc" in command else (0, "")

        logs = []
        with patch.object(self.service, "capture", side_effect=capture):
            repaired = self.service.refresh_collation_versions("DEMO", log=logs.append)

        self.assertEqual(["postgres", "template1"], repaired)
        repair = commands[-1]
        self.assertIn("postgresql-DEMO", repair)
        # La version n'est enregistrée qu'une fois les index reconstruits : psql s'arrête à la première erreur.
        self.assertIn("ON_ERROR_STOP=1", repair)
        self.assertEqual(
            [
                '\\connect "postgres"',
                'REINDEX DATABASE "postgres"',
                'ALTER DATABASE "postgres" REFRESH COLLATION VERSION',
                '\\connect "template1"',
                'REINDEX DATABASE "template1"',
                'ALTER DATABASE "template1" REFRESH COLLATION VERSION',
            ],
            [repair[index + 1] for index, argument in enumerate(repair) if argument == "-c"],
        )
        self.assertTrue(logs[-1].endswith("postgres, template1"))

    def test_collation_check_is_silent_when_in_line_or_before_postgresql_15(self):
        for listing in ((0, ""), (1, 'ERROR:  column "datcollversion" does not exist')):
            with self.subTest(listing=listing):
                commands = []

                def capture(command, cwd=None, timeout=10, listing=listing, commands=commands, **_kwargs):
                    commands.append(list(command))
                    return listing

                logs = []
                with patch.object(self.service, "capture", side_effect=capture):
                    self.assertEqual([], self.service.refresh_collation_versions("DEMO", log=logs.append))
                self.assertEqual(1, len(commands))
                self.assertEqual([], logs)

    def test_failed_collation_repair_never_blocks_the_action(self):
        def capture(command, cwd=None, timeout=10, **_kwargs):
            return (0, "postgres") if "-Atc" in command else (1, "ERROR:  could not create unique index")

        logs = []
        with patch.object(self.service, "capture", side_effect=capture):
            self.assertEqual([], self.service.refresh_collation_versions("DEMO", log=logs.append))

        self.assertTrue(logs[-1].startswith("Index des bases non reconstruits"))
        self.assertIn("could not create unique index", logs[-1])

    def test_server_warnings_never_pass_for_a_query_result(self):
        # Avertissement écrit par PostgreSQL à chaque connexion après un changement d'image.
        warning = 'WARNING:  database "postgres" has a collation version mismatch'
        service = ProjectService(self.settings, self.root)
        completed = subprocess.CompletedProcess([], 0, stdout="", stderr=warning)

        with patch("odoo_manager_core.project_service.jobs.run_process", return_value=completed):
            self.assertEqual([], service._postgres_lines("DEMO", "postgres", "select 1 where false;"))
            self.assertEqual((0, warning), service.capture(["docker", "compose", "version"]))

    def test_database_links_are_aligned_in_every_database_with_one_command(self):
        commands = []

        def capture(command, cwd=None, timeout=10, **_kwargs):
            command = list(command)
            commands.append(command)
            if "port" in command:
                return 1, ""
            if "-Atc" in command:
                return 0, "client_a\nclient_b"
            return (
                0,
                "client_a|report.url\nclient_a|web.base.url\nclient_b|database.expiration_date\nintrus|web.base.url",
            )

        logs = []
        with patch.object(self.service, "capture", side_effect=capture):
            self.service.align_database_urls("DEMO", log=logs.append)

        align = commands[-1]
        self.assertEqual(['\\connect "client_a"', '\\connect "client_b"'], [arg for arg in align if "connect" in arg])
        self.assertEqual(4, align.count("-c"))
        self.assertIn("http://dev.DEMO.localhost", align[-1])
        self.assertEqual(
            [
                "Liens de la base client_a (e-mails, portail, PDF) dirigés vers http://dev.DEMO.localhost",
                "Base client_b : avertissement d'abonnement Odoo retiré (date repoussée d'un an)",
            ],
            logs,
        )

    def test_database_links_check_never_blocks_the_start(self):
        for listing, align in (((1, "connection refused"), (0, "")), ((0, "client_a"), (1, "psql: erreur"))):
            with self.subTest(listing=listing, align=align):

                def capture(command, cwd=None, timeout=10, listing=listing, align=align, **_kwargs):
                    command = list(command)
                    if "psql" not in command:
                        return 1, ""
                    return listing if "-Atc" in command else align

                logs = []
                with patch.object(self.service, "capture", side_effect=capture):
                    self.service.align_database_urls("DEMO", log=logs.append)
                self.assertEqual(1, len(logs))
                self.assertTrue(logs[0].startswith("Liens des bases non vérifiés"))

    def test_orphan_report_expressions_of_the_module_are_deleted_through_the_postgres_role(self):
        def capture(command, cwd=None, timeout=10, **_kwargs):
            self.runner.captures.append((list(command), cwd, timeout))
            return 0, "163\n174\n"

        logs = []
        with patch.object(self.service, "capture", side_effect=capture):
            removed = self.service.remove_orphan_report_expressions("DEMO", "db1", "l10n_fr", log=logs.append)

        self.assertEqual(2, removed)
        sql = self.runner.captures[-1][0][-1]
        self.assertIn("postgresql-DEMO", self.runner.captures[-1][0])
        self.assertIn("line_data.module = 'l10n_fr'", sql)
        self.assertIn("account_report_external_value", sql)
        self.assertTrue(any("2 expression(s)" in line for line in logs))

    def test_orphan_report_expression_cleanup_validates_the_module_name(self):
        with self.assertRaises(ValueError):
            self.service.remove_orphan_report_expressions("DEMO", "db1", "l10n_fr'; DROP TABLE x; --")

        self.assertEqual([], self.runner.captures)


# Journal Odoo d'une base dont un module importe un paquet absent du conteneur (cas réel, Odoo 16).
MISSING_OPENAI_LOG = """2026-10-05 20:32:44,000 420 INFO ? odoo: Odoo version 16.0
2026-10-05 20:32:48,288 420 INFO aca odoo.modules.loading: loading 361 modules...
2026-10-05 20:32:48,358 420 CRITICAL aca odoo.modules.module: Couldn't load module is_chatgpt_integration
2026-10-05 20:32:48,358 420 CRITICAL aca odoo.modules.module: No module named 'openai'
2026-10-05 20:32:48,363 420 ERROR aca odoo.modules.registry: Failed to load registry
Traceback (most recent call last):
  File "/home/odoo/srv/server/addons/is_chatgpt_integration/models/mail_channel.py", line 4, in <module>
    from openai import OpenAI
ModuleNotFoundError: No module named 'openai'
"""
BROKEN_REGISTRY_LOG = (
    "2026-10-05 20:32:44,000 420 INFO ? odoo: Odoo version 16.0\n"
    + (
        "2026-10-05 20:32:48,363 420 ERROR aca odoo.modules.registry: Failed to load registry\n"
        "Traceback (most recent call last):\n"
        'psycopg2.errors.UndefinedTable: relation "ir_module_module" does not exist\n'
    )
    * 3
)
BROKEN_DSN_LOG = """2026-12-02 14:34:14,000 424 INFO ? odoo: Odoo version 15.0
2026-12-02 14:34:14,299 424 ERROR ? werkzeug: Error on request:
Traceback (most recent call last):
  File "/home/odoo/srv/server/odoo/odoo/sql_db.py", line 719, in _dsn_to_dict
    return dict(value.split('=', 1) for value in dsn.strip().split())
ValueError: dictionary update sequence element #3 has length 1; 2 is required - - -
"""


class OdooStartupRepairTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        (self.root / "DEMO" / "init").mkdir(parents=True)
        (self.root / "DEMO" / "compose.yml").write_text("services: {}\n", encoding="utf-8")
        (self.root / "DEMO" / "odoo.conf").write_text("[options]\ndb_user = odoo_demo\n", encoding="utf-8")
        self.runner = FakeRunner()
        self.service = ProjectService(ManagerSettings.from_dict({}, str(self.root)), self.root, runner=self.runner)
        self.odoo_log = MISSING_OPENAI_LOG
        self.http_answers = []
        original_capture = self.runner.capture

        def capture(command, cwd=None, timeout=10):
            if "python3" in command and "/web/login" in command[-2]:
                return self.http_answers.pop(0) if self.http_answers else (0, "HTTP 303")
            if command[-2:-1] == ["-c"] and "odoo.log" in command[-1] and "tail -n 600" in command[-1]:
                return 0, self.odoo_log
            return original_capture(command, cwd, timeout)

        self.runner.capture = capture

    def tearDown(self):
        self.temporary.cleanup()

    def test_a_missing_python_package_is_reported_instead_of_waiting_ten_minutes(self):
        self.http_answers = [(1, "HTTP 500")]

        with self.assertRaises(MissingPythonDependency) as raised:
            self.service.wait_odoo_http("odoo-DEMO", log=lambda _line: None, sleep=lambda _seconds: None)

        self.assertEqual("openai", raised.exception.package)

    def test_a_database_that_never_loads_stops_the_wait_with_the_odoo_error(self):
        self.odoo_log = BROKEN_REGISTRY_LOG
        self.http_answers = [(1, "HTTP 500")]

        with self.assertRaisesRegex(OdooError, r"n'arrive pas à ouvrir la base \(3 essais\).*ir_module_module"):
            self.service.wait_odoo_http("odoo-DEMO", log=lambda _line: None, sleep=lambda _seconds: None)

    def test_start_relaunches_a_running_server_with_the_broken_dsn_parser(self):
        self.odoo_log = BROKEN_DSN_LOG
        self.http_answers = [(1, "HTTP 500"), (0, "HTTP 303")]
        self.runner.odoo_states = ["running", "running", "absent"]

        self.service.start_odoo_server("DEMO", sleep=lambda _seconds: None)

        commands = [command for command, _cwd in self.runner.streams]
        stop = next(index for index, command in enumerate(commands) if "pkill" in command[-1])
        launch = next(index for index, command in enumerate(commands) if "LOG_ATTACHMENTS=False" in command)
        self.assertLess(stop, launch)
        self.assertIn("staticmethod(parse_dsn)", commands[launch][-1])

    def test_start_reports_the_dsn_error_without_restarting_a_fresh_process(self):
        self.runner.odoo_server_running = False
        self.odoo_log = BROKEN_DSN_LOG
        self.http_answers = [(1, "HTTP 500")]

        with self.assertRaisesRegex(OdooError, "connexion PostgreSQL"):
            self.service.start_odoo_server("DEMO", sleep=lambda _seconds: None)

        commands = [command for command, _cwd in self.runner.streams]
        self.assertEqual(1, sum("LOG_ATTACHMENTS=False" in command for command in commands))
        self.assertFalse(any("pkill" in command[-1] for command in commands))

    def test_start_installs_the_missing_package_records_it_and_relaunches_odoo(self):
        self.runner.odoo_server_running = False
        self.http_answers = [(1, "HTTP 500"), (0, "HTTP 303")]
        logs = []

        self.service.start_odoo_server("DEMO", log=logs.append, sleep=lambda _seconds: None)

        commands = [command for command, _cwd in self.runner.streams]
        installs = [command for command in commands if "pip install" in " ".join(command)]
        self.assertEqual(1, len(installs))
        self.assertEqual("openai", installs[0][-1])
        launches = [command for command in commands if "-d" in command and "odoo-DEMO" in command]
        self.assertEqual(2, len(launches))
        requirements = (self.root / "DEMO" / "init" / "requirements_pip.txt").read_text(encoding="utf-8")
        self.assertEqual("openai\n", requirements)

    def test_a_start_blocked_by_a_full_disk_cleans_the_leftovers_then_retries(self):
        attempts = []

        def compose_up(project, path, log=None, recreate_changed=False):
            attempts.append(project)
            if len(attempts) == 1:
                raise RuntimeError("Docker Compose n'a pas démarré correctement.")

        self.runner.statuses = {"odoo-DEMO": "exited"}
        with (
            patch.object(self.service, "start_traefik"),
            patch.object(self.service, "compose_up_project", side_effect=compose_up),
            patch.object(self.service, "remove_odoo_restore_leftovers", return_value=34 * 1024**3) as cleanup,
            patch.object(self.service, "detach_odoo_from_container_command"),
            patch.object(self.service, "wait_for_container"),
            patch.object(self.service, "wait_for_odoo_container_initialization"),
            patch.object(self.service, "tune_postgres"),
            patch.object(self.service, "trust_pgvector_extension") as trust,
            patch.object(self.service, "align_database_urls") as align,
        ):
            self.service.start_project_containers("DEMO", log=lambda _line: None)

        trust.assert_called_once_with("DEMO", log=ANY)
        align.assert_called_once_with("DEMO", log=ANY)
        self.assertEqual(["DEMO", "DEMO"], attempts)
        self.assertTrue(any(command[-2:] == ["start", "odoo-DEMO"] for command, _cwd, _t in self.runner.captures))
        self.assertGreaterEqual(cleanup.call_count, 1)

    def test_a_start_failure_without_leftovers_is_reported_as_is(self):
        self.runner.statuses = {"odoo-DEMO": "running"}
        with (
            patch.object(self.service, "start_traefik"),
            patch.object(self.service, "compose_up_project", side_effect=RuntimeError("image introuvable")) as up,
            patch.object(self.service, "remove_odoo_restore_leftovers", return_value=0),
        ):
            with self.assertRaisesRegex(RuntimeError, "image introuvable"):
                self.service.start_project_containers("DEMO", log=lambda _line: None)

        self.assertEqual(1, up.call_count)

    def test_restore_leftovers_report_the_space_they_freed(self):
        original_capture = self.runner.capture
        self.runner.capture = lambda command, cwd=None, timeout=10: (
            (0, "removed 4470944 /tmp/tmp4ec5auql\nremoved 30408344 /tmp/tmpvyrbvney")
            if "dump.sql" in command[-1]
            else original_capture(command, cwd, timeout)
        )
        logs = []

        freed = self.service.remove_odoo_restore_leftovers("DEMO", log=logs.append)

        self.assertEqual((4470944 + 30408344) * 1024, freed)
        self.assertIn("33,3 Go libérés", logs[0])

    def test_dump_is_piped_to_psql_as_the_odoo_role_with_session_options(self):
        fed = {}

        def feed(command, produce, log=None, on_error_line=None):
            sink = io.BytesIO()
            produce(sink)
            fed["command"] = list(command)
            fed["data"] = sink.getvalue()
            on_error_line('psql:<stdin>:3: ERROR:  type "vector" does not exist')
            return 0

        self.runner.feed = feed
        buffer = io.BytesIO()
        dump = b"CREATE TABLE t (id integer);\nCOPY t (id) FROM stdin;\n1\n\\.\n"
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("dump.sql", dump)
        with zipfile.ZipFile(buffer) as archive:
            errors = self.service.load_database_dump(
                "DEMO", "client", archive, archive.getinfo("dump.sql"), options="-c synchronous_commit=off"
            )

        self.assertEqual(1, errors)
        self.assertEqual(dump, fed["data"])
        command = fed["command"]
        self.assertEqual(["exec", "-i", "-e", "PGOPTIONS=-c synchronous_commit=off", "postgresql-DEMO"], command[1:6])
        self.assertEqual(["-U", "odoo_demo", "-d", "client"], command[-4:])

    def test_a_psql_crash_fails_the_restoration(self):
        self.runner.feed = lambda command, produce, log=None, on_error_line=None: 2
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("dump.sql", "SELECT 1;\n")
        with zipfile.ZipFile(buffer) as archive:
            with self.assertRaisesRegex(RuntimeError, r"s'est arrêté net .* \(psql, code 2\)"):
                self.service.load_database_dump("DEMO", "client", archive, archive.getinfo("dump.sql"))

    def test_restore_database_creates_each_extension_in_the_dump_schema(self):
        self.service.create_restore_database(
            "DEMO", "client", {"unaccent": "unaccent_schema", "vector": ""}, log=lambda _line: None
        )

        statements = [command[-1] for command, _cwd, _timeout in self.runner.captures if "-c" in command]
        self.assertIn('CREATE EXTENSION IF NOT EXISTS "pg_trgm";', statements)
        self.assertIn(
            'CREATE SCHEMA IF NOT EXISTS "unaccent_schema" AUTHORIZATION "odoo_demo"; '
            'CREATE EXTENSION IF NOT EXISTS "unaccent" WITH SCHEMA "unaccent_schema";',
            statements,
        )
        self.assertIn('CREATE EXTENSION IF NOT EXISTS "vector";', statements)

    def fake_psql_sessions(self, crash_on=None):
        """Sessions psql simulées : chaque `\\echo` répond aussitôt, comme psql après l'instruction."""
        sessions = []

        class Input:
            def __init__(self, on_output_line):
                self.received = []
                self.on_output_line = on_output_line

            def write(self, data):
                text = data.decode()
                self.received.append(text)
                if crash_on and crash_on in text:
                    self.on_output_line(None)
                    return
                for line in text.splitlines():
                    if line.startswith("\\echo "):
                        self.on_output_line(line.split(" ", 1)[1])

            def flush(self):
                pass

        def feed(command, produce, log=None, on_error_line=None, on_output_line=None):
            if on_output_line is None:
                # Session qui charge les données : tout passe d'un bloc.
                sink = io.BytesIO()
                produce(sink)
                sessions.append(("data", sink.getvalue().decode()))
                return 0
            stdin = Input(on_output_line)
            produce(stdin)
            sessions.append(("post-data", "".join(stdin.received)))
            return 1 if crash_on and crash_on in "".join(stdin.received) else 0

        self.runner.feed = feed
        self.runner.database_query_outputs = {
            "relkind = 'p'": "f",
            "pg_relation_size": "public.res_partner|819200\npublic.res_users|8192",
        }
        return sessions

    def load_dump_with_post_data(self, sessions=2, on_post_data=None):
        dump = (
            b"SET statement_timeout = 0;\n"
            b"SELECT pg_catalog.set_config('search_path', '', false);\n"
            b"CREATE TABLE public.res_partner (id integer, user_id integer);\n"
            b"CREATE TABLE public.res_users (id integer);\n"
            b"COPY public.res_partner (id, user_id) FROM stdin;\n1\t1\n\\.\n"
            b"ALTER TABLE ONLY public.res_partner\n    ADD CONSTRAINT res_partner_pkey PRIMARY KEY (id);\n"
            b"ALTER TABLE ONLY public.res_users\n    ADD CONSTRAINT res_users_pkey PRIMARY KEY (id);\n"
            b"CREATE INDEX res_partner_user_id_index ON public.res_partner USING btree (user_id);\n"
            b"ALTER TABLE ONLY public.res_partner\n    ADD CONSTRAINT res_partner_user_id_fkey FOREIGN KEY (user_id) "
            b"REFERENCES public.res_users(id) ON DELETE SET NULL;\n"
            b"\\unrestrict key\n"
        )
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("dump.sql", dump)
        with zipfile.ZipFile(buffer) as archive:
            return self.service.load_database_dump(
                "DEMO",
                "client",
                archive,
                archive.getinfo("dump.sql"),
                options="-c maintenance_work_mem=512MB",
                post_data_sessions=sessions,
                on_post_data=on_post_data,
                post_data_options="-c maintenance_work_mem=256MB",
            )

    def test_post_data_is_built_by_several_sessions_after_the_data(self):
        sessions = self.fake_psql_sessions()

        self.assertEqual(0, self.load_dump_with_post_data())

        kind, data = sessions[0]
        self.assertEqual("data", kind)
        self.assertTrue(data.endswith("1\t1\n\\.\n"))
        self.assertNotIn("ADD CONSTRAINT", data)
        post_data = [text for kind, text in sessions if kind == "post-data"]
        self.assertEqual(2, len(post_data))
        for text in post_data:
            # Chaque session reprend les réglages de l'en-tête du dump avant toute instruction.
            self.assertTrue(text.startswith("SET statement_timeout = 0;\nSELECT pg_catalog.set_config("))
        everything = "".join(post_data)
        self.assertIn("ADD CONSTRAINT res_partner_pkey PRIMARY KEY (id);\n\\echo ", everything)
        self.assertLess(
            everything.index("res_partner_pkey"), everything.index("CREATE INDEX res_partner_user_id_index")
        )
        self.assertIn("REFERENCES public.res_users(id) ON DELETE SET NULL NOT VALID;", everything)
        self.assertIn("ALTER TABLE ONLY public.res_partner VALIDATE CONSTRAINT res_partner_user_id_fkey;", everything)
        self.assertNotIn("unrestrict", everything)
        commands = [command for command, _cwd, _timeout in self.runner.captures if "-Atc" in command]
        self.assertTrue(any("relkind = 'p'" in command[-1] for command in commands))

    def test_post_data_callback_occurs_after_loading_data_and_before_indexes(self):
        sessions = self.fake_psql_sessions()
        at_callback = []
        self.assertEqual(0, self.load_dump_with_post_data(on_post_data=lambda: at_callback.append(list(sessions))))
        self.assertEqual(1, len(at_callback))
        self.assertEqual(["data"], [kind for kind, _ in at_callback[0]])
        self.assertTrue(any(kind == "post-data" for kind, _ in sessions))

    def test_a_crashed_post_data_session_fails_the_restoration(self):
        self.fake_psql_sessions(crash_on="VALIDATE CONSTRAINT")

        with patch("odoo_manager_core.project_service.job_progress.measure") as measure:
            with self.assertRaisesRegex(RuntimeError, r"avant la fin \(psql, code 1\)"):
                self.load_dump_with_post_data()
        # Instructions comptées une à une, mais jamais 100 % tant qu'une tâche n'est pas finie.
        post_data = [call.args for call in measure.call_args_list if call.args[1] > 819200 // 8192]
        self.assertTrue(post_data)
        self.assertTrue(all(current < total for current, total in post_data))

    def test_post_data_progress_counts_each_statement_and_ends_at_100_percent(self):
        sessions = self.fake_psql_sessions()

        with patch("odoo_manager_core.project_service.job_progress.measure") as measure:
            self.load_dump_with_post_data()

        post_data = "".join(text for kind, text in sessions if kind == "post-data")
        self.assertEqual(5, post_data.count("_statement__"))
        current, total = measure.call_args_list[-1].args
        self.assertEqual(total, current)

    def test_partitioned_tables_keep_a_single_post_data_session(self):
        sessions = self.fake_psql_sessions()
        self.runner.database_query_outputs["relkind = 'p'"] = "t"

        self.load_dump_with_post_data()

        post_data = [text for kind, text in sessions if kind == "post-data"]
        self.assertEqual(1, len(post_data))
        self.assertIn("ON DELETE SET NULL;", post_data[0])
        self.assertNotIn("NOT VALID", post_data[0])


if __name__ == "__main__":
    unittest.main()
