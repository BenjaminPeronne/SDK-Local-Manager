import http.client
import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path, PurePosixPath, PureWindowsPath
from unittest.mock import ANY, Mock, PropertyMock, call, patch

import odoo_manager_web as web
from odoo_manager_core import command_output, database_restore, job_progress, job_queue
from odoo_manager_core.config import ManagerSettings
from odoo_manager_core.http_routes import RouteRequest
from odoo_manager_core.traefik import reset_traefik_entrypoint_cache

_ERROR_LOG_SANDBOX = None
_ERROR_LOG_PATCH = None


def setUpModule():
    """Le journal d'erreurs du poste reste intact pendant les tests.

    Une action volontairement mise en échec, ou une réponse HTTP d'erreur, est enregistrée
    par `record_manager_error`. Sans cette redirection, ces entrées de test apparaissaient
    dans l'écran « Erreurs » du gestionnaire installé sur la même machine.
    """
    global _ERROR_LOG_SANDBOX, _ERROR_LOG_PATCH
    _ERROR_LOG_SANDBOX = tempfile.TemporaryDirectory(prefix="odoo-manager-tests-")
    _ERROR_LOG_PATCH = patch.object(web, "ERROR_LOG_PATH", Path(_ERROR_LOG_SANDBOX.name) / "errors.jsonl")
    _ERROR_LOG_PATCH.start()


def tearDownModule():
    if _ERROR_LOG_PATCH is not None:
        _ERROR_LOG_PATCH.stop()
    if _ERROR_LOG_SANDBOX is not None:
        _ERROR_LOG_SANDBOX.cleanup()


class CorsTests(unittest.TestCase):
    def test_allows_packaged_electron_origin(self):
        handler = Mock()
        handler.headers = {"Origin": "app://sdk"}
        web.add_cors_headers(handler)
        handler.send_header.assert_any_call("Access-Control-Allow-Origin", "app://sdk")

    def test_rejects_unknown_origin(self):
        handler = Mock()
        handler.headers = {"Origin": "https://example.invalid"}

        web.add_cors_headers(handler)

        handler.send_header.assert_not_called()


class FileVersionTests(unittest.TestCase):
    def test_version_is_reread_only_when_the_file_changes(self):
        with tempfile.TemporaryDirectory() as temp:
            release = Path(temp) / "release.py"
            pattern = r"version_info\s*=\s*\((\d+),\s*(\d+)"
            release.write_text("version_info = (18, 0, 0)", encoding="utf-8")
            self.assertEqual(web.file_version(release, pattern), "18.0")
            with patch.object(Path, "read_text", side_effect=AssertionError("read again")):
                self.assertEqual(web.file_version(release, pattern), "18.0")
            release.write_text("version_info = (19, 0, 0)", encoding="utf-8")
            os.utime(release, ns=(1, 1))
            self.assertEqual(web.file_version(release, pattern), "19.0")
            self.assertEqual(web.file_version(Path(temp) / "absent.py", pattern), "")


class PathIsRelativeToTests(unittest.TestCase):
    def test_matches_pathlib_for_windows_and_posix_paths(self):
        cases = [
            (PureWindowsPath(r"C:\ws\p\odoo\addons-store\mod"), PureWindowsPath(r"C:\ws\p\odoo\addons-store")),
            (PureWindowsPath(r"c:\WS\p\odoo\addons-store\mod"), PureWindowsPath(r"C:\ws\p\odoo\addons-store")),
            (PureWindowsPath(r"C:\ws\p\odoo\addons-store"), PureWindowsPath(r"C:\ws\p\odoo\addons-store")),
            (PureWindowsPath(r"C:\ws\p\odoo\addons-store-evil\mod"), PureWindowsPath(r"C:\ws\p\odoo\addons-store")),
            (PureWindowsPath(r"C:\ws\p\odoo"), PureWindowsPath(r"C:\ws\p\odoo\addons-store")),
            (PureWindowsPath(r"D:\ws\p\odoo\addons-store\mod"), PureWindowsPath(r"C:\ws\p\odoo\addons-store")),
            (PureWindowsPath(r"C:\ws\mod"), PureWindowsPath("C:\\")),
            (PureWindowsPath(r"\\wsl.localhost\Ubuntu\home\p\mod"), PureWindowsPath(r"\\wsl.localhost\Ubuntu\home")),
            (PurePosixPath("/ws/p/odoo/addons-store/mod"), PurePosixPath("/ws/p/odoo/addons-store")),
            (PurePosixPath("/ws/P/odoo/addons-store/mod"), PurePosixPath("/ws/p/odoo/addons-store")),
            (PurePosixPath("/ws/p/odoo/addons-store2"), PurePosixPath("/ws/p/odoo/addons-store")),
            (PurePosixPath("/ws/mod"), PurePosixPath("/")),
            (PurePosixPath("relative/mod"), PurePosixPath("/relative")),
        ]
        for path, parent in cases:
            with self.subTest(path=str(path), parent=str(parent)):
                self.assertEqual(web.path_is_relative_to(path, parent), path.is_relative_to(parent))


class LocalApiRequestGuardTests(unittest.TestCase):
    def setUp(self):
        self.token_patch = patch.object(web, "API_TOKEN", "s3cret-token")
        self.token_patch.start()
        self.addCleanup(self.token_patch.stop)
        self.temporary = tempfile.TemporaryDirectory()
        self.error_log = Path(self.temporary.name) / "errors.jsonl"
        self.error_patch = patch.object(web, "ERROR_LOG_PATH", self.error_log)
        self.error_patch.start()
        self.server = web.ManagerHTTPServer(("127.0.0.1", 0), web.Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.error_patch.stop()
        self.temporary.cleanup()

    def post_report(self, message, headers):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        body = json.dumps({"message": message})
        connection.request(
            "POST", "/api/errors/report", body=body, headers={"Host": f"127.0.0.1:{self.port}", **headers}
        )
        status = connection.getresponse().status
        connection.close()
        return status

    def logged(self, message):
        return self.error_log.exists() and message in self.error_log.read_text(encoding="utf-8")

    def test_browser_csrf_and_dns_rebinding_requests_are_rejected_before_any_action(self):
        attacks = {
            "csrf-text-plain": {"Origin": "https://evil.example", "Content-Type": "text/plain"},
            "csrf-null-origin": {"Origin": "null", "Content-Type": "application/json"},
            "rebinding": {"Host": f"attacker.example:{self.port}", "Content-Type": "application/json"},
        }
        for message, headers in attacks.items():
            with self.subTest(message=message):
                self.assertEqual(403, self.post_report(message, headers))
                self.assertFalse(self.logged(message))

    def test_trusted_clients_and_json_content_type_are_required(self):
        token = {"X-SDK-Manager-Token": "s3cret-token"}
        self.assertEqual(
            201, self.post_report("electron", {**token, "Origin": "app://sdk", "Content-Type": "application/json"})
        )
        self.assertEqual(
            201,
            self.post_report(
                "next-dev", {**token, "Origin": "http://localhost:3000", "Content-Type": "application/json"}
            ),
        )
        self.assertEqual(201, self.post_report("local-client", {**token, "Content-Type": "application/json"}))
        self.assertEqual(
            400, self.post_report("no-json", {**token, "Origin": "app://sdk", "Content-Type": "text/plain"})
        )
        self.assertTrue(self.logged("electron") and self.logged("next-dev") and self.logged("local-client"))
        self.assertFalse(self.logged("no-json"))

    def get_status(self, path, headers=None, method="GET"):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        connection.request(method, path, headers={"Host": f"127.0.0.1:{self.port}", **(headers or {})})
        status = connection.getresponse().status
        connection.close()
        return status

    def test_without_an_application_token_requests_are_denied(self):
        with patch.object(web, "API_TOKEN", ""):
            self.assertEqual(401, self.get_status("/api/version"))
            self.assertEqual(401, self.get_status("/api/version", {"X-SDK-Manager-Token": "anything"}))

    def test_the_application_token_is_required_on_every_route(self):
        with patch.object(web, "API_TOKEN", "s3cret-token"):
            self.assertEqual(401, self.get_status("/api/version"))
            self.assertEqual(401, self.get_status("/api/version", {"X-SDK-Manager-Token": "wrong"}))
            self.assertEqual(401, self.post_report("forged", {"Content-Type": "application/json"}))
            self.assertFalse(self.logged("forged"))
            self.assertEqual(200, self.get_status("/api/version", {"X-SDK-Manager-Token": "s3cret-token"}))
            self.assertEqual(200, self.get_status("/api/version", {"Authorization": "Bearer s3cret-token"}))

    def test_sensitive_routes_and_streams_reject_a_forged_local_client(self):
        for method, path in (
            ("POST", "/api/jobs"),
            ("POST", "/api/system/shutdown"),
            ("POST", "/api/projects/demo/database-restore"),
            ("DELETE", "/api/jobs"),
            ("GET", "/api/stream"),
            ("GET", "/api/projects/demo/logs/stream"),
        ):
            with self.subTest(method=method, path=path):
                self.assertEqual(401, self.get_status(path, {"Origin": "app://sdk"}, method=method))

    def test_authenticated_sse_sends_events(self):
        with (
            patch.object(web, "docker_status", return_value={}),
            patch.object(web, "overview", return_value={"projects": []}),
            patch.object(web, "system_status_snapshot", return_value={}),
        ):
            connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
            try:
                connection.request("GET", "/api/stream", headers={"X-SDK-Manager-Token": "s3cret-token"})
                response = connection.getresponse()
                self.assertEqual(200, response.status)
                self.assertEqual("text/event-stream; charset=utf-8", response.getheader("Content-Type"))
                self.assertEqual(b"retry: 2000\n", response.readline())
                self.assertEqual(b"\n", response.readline())
                self.assertEqual(b"event: overview\n", response.readline())
            finally:
                connection.close()

    def test_a_token_in_the_address_is_accepted_only_outside_the_packaged_app(self):
        with patch.object(web, "API_TOKEN", "s3cret-token"):
            self.assertEqual(200, self.get_status("/api/version?sdk_token=s3cret-token"))
            self.assertEqual(401, self.get_status("/api/version?sdk_token=wrong"))
            with patch.object(web.sys, "frozen", True, create=True):
                self.assertEqual(401, self.get_status("/api/version?sdk_token=s3cret-token"))

    def test_a_container_going_through_the_development_proxy_gets_no_token(self):
        """Un module Odoo joint `next dev` par host.docker.internal:3000 (ou une route Traefik vers
        l'interface) : le proxy remplace Host par celui du backend, et l'Origin se forge. Seul le
        jeton que la page tient du lien de odoo_next_gui.sh distingue le navigateur."""
        relayed = {"X-Forwarded-Host": "host.docker.internal:3000", "Content-Type": "application/json"}
        forged_origin = {**relayed, "Origin": "http://127.0.0.1:3000"}
        with patch.object(web, "API_TOKEN", "s3cret-token"):
            self.assertEqual(401, self.get_status("/api/settings", relayed))
            self.assertEqual(401, self.post_report("container", relayed))
            self.assertEqual(401, self.post_report("container-origin", forged_origin))
            self.assertFalse(self.logged("container") or self.logged("container-origin"))
            page = {"Origin": "http://127.0.0.1:3000", "X-SDK-Manager-Token": "s3cret-token"}
            self.assertEqual(201, self.post_report("page", {**relayed, **page}))
            self.assertEqual(200, self.get_status("/api/settings", {"X-SDK-Manager-Token": "s3cret-token"}))

    def test_the_development_proxy_does_not_hand_out_the_token(self):
        root = Path(__file__).resolve().parents[1]
        next_config = (root / "odoo-manager-next" / "next.config.ts").read_text(encoding="utf-8")
        launcher = (root / "odoo_next_gui.sh").read_text(encoding="utf-8")
        self.assertNotIn("ODOO_MANAGER_API_TOKEN", next_config)
        self.assertNotIn("sdk_token", next_config)
        self.assertNotIn("export ODOO_MANAGER_API_TOKEN", launcher)
        self.assertIn('INTERFACE_URL="$FRONTEND_URL/#sdk_token=$ODOO_MANAGER_API_TOKEN"', launcher)

    def test_packaged_backend_refuses_the_development_interface_origin(self):
        headers = {"Host": "127.0.0.1:18765", "Origin": "http://localhost:3000"}
        self.assertEqual("", web.untrusted_request_reason(headers))
        with patch.object(web.sys, "frozen", True, create=True):
            self.assertTrue(web.untrusted_request_reason(headers))
            self.assertEqual("", web.untrusted_request_reason({**headers, "Origin": "app://sdk"}))

    def test_cors_preflight_needs_no_token_but_a_foreign_origin_is_still_refused(self):
        with patch.object(web, "API_TOKEN", "s3cret-token"):
            self.assertEqual(204, self.get_status("/api/jobs", {"Origin": "app://sdk"}, method="OPTIONS"))
            self.assertEqual(403, self.get_status("/api/jobs", {"Origin": "https://evil.example"}, method="OPTIONS"))

    def test_a_missing_token_refusal_stays_readable_by_the_interface_only(self):
        def allowed_origin(origin):
            connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
            connection.request("GET", "/api/bootstrap", headers={"Host": f"127.0.0.1:{self.port}", "Origin": origin})
            response = connection.getresponse()
            connection.close()
            return response.status, response.getheader("Access-Control-Allow-Origin")

        self.assertEqual((401, "http://localhost:3000"), allowed_origin("http://localhost:3000"))
        self.assertEqual((403, None), allowed_origin("https://evil.example"))

    def test_hostname_parsing_accepts_only_loopback_names(self):
        self.assertEqual("127.0.0.1", web.request_hostname("127.0.0.1:18765"))
        self.assertEqual("::1", web.request_hostname("[::1]:18765"))
        self.assertEqual("localhost", web.request_hostname("LOCALHOST"))
        self.assertEqual("", web.untrusted_request_reason({"Host": "localhost:18765"}))
        for host in ("192.168.1.16:18765", "127.0.0.1.evil.example", "", "[::1"):
            self.assertTrue(web.untrusted_request_reason({"Host": host}), host)


class ApiContractTests(unittest.TestCase):
    """L'API publie sa version et ses capacités, et le contrat suit le code."""

    def setUp(self):
        self.token_patch = patch.object(web, "API_TOKEN", "contract-test-token")
        self.token_patch.start()
        self.addCleanup(self.token_patch.stop)
        self.server = web.ManagerHTTPServer(("127.0.0.1", 0), web.Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def get(self, path):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        connection.request(
            "GET", path, headers={"Host": f"127.0.0.1:{self.port}", "X-SDK-Manager-Token": "contract-test-token"}
        )
        response = connection.getresponse()
        status, body = response.status, response.read().decode("utf-8")
        connection.close()
        return status, json.loads(body)

    def test_version_identifies_the_service_before_any_other_call(self):
        status, payload = self.get("/api/version")

        self.assertEqual(200, status)
        self.assertEqual(web.APP_VERSION, payload["application"])
        self.assertEqual(web.API_VERSION, payload["api"])
        self.assertIn("instance_id", payload)

    def test_capabilities_publish_the_routes_and_the_actions(self):
        status, payload = self.get("/api/capabilities")

        self.assertEqual(200, status)
        self.assertEqual(web.APP_VERSION, payload["application"])
        self.assertEqual(sorted(web.API_ACTIONS), sorted(payload["actions"]))
        self.assertIn("/api/capabilities", payload["endpoints"]["GET"])
        self.assertIn("/api/jobs", payload["endpoints"]["POST"])
        self.assertEqual(web.platform_id(), payload["features"]["platform"])

    def test_published_actions_match_the_dispatcher(self):
        self.assertEqual(sorted(web.JOB_ACTIONS), sorted(web.API_ACTIONS))

    def test_published_endpoints_match_the_served_routes(self):
        for method, published in web.API_ENDPOINTS.items():
            with self.subTest(method=method):
                self.assertEqual(sorted(published), sorted(web.ROUTER.templates(method)))
        self.assertEqual({"GET", "POST", "DELETE"}, set(web.API_ENDPOINTS))

    def test_reading_a_vanished_project_is_a_quiet_404(self):
        # Le projet vient d'être supprimé alors que l'interface rafraîchit encore ses modules :
        # ni alerte, ni entrée dans le journal d'erreurs.
        with tempfile.TemporaryDirectory() as temporary:
            error_file = Path(temporary) / "errors.jsonl"
            with (
                patch.object(web, "ERROR_LOG_PATH", error_file),
                patch("odoo_manager_web.project_dirs", return_value=[]),
            ):
                status, payload = self.get("/api/projects/ghost/addon-links")
                entries = web.manager_errors_snapshot()["entries"]

        self.assertEqual(404, status)
        self.assertEqual("project_not_found", payload["code"])
        self.assertEqual("Projet introuvable.", payload["error"])
        self.assertEqual([], entries)

    def test_invalid_project_name_stays_a_logged_400(self):
        with tempfile.TemporaryDirectory() as temporary:
            error_file = Path(temporary) / "errors.jsonl"
            with patch.object(web, "ERROR_LOG_PATH", error_file):
                status, payload = self.get("/api/projects/bad%20name/addon-links")
                entries = web.manager_errors_snapshot()["entries"]

        self.assertEqual(400, status)
        self.assertNotIn("code", payload)
        self.assertEqual(1, len(entries))

    def test_application_version_follows_the_manifests(self):
        package = json.loads(
            (Path(__file__).resolve().parents[1] / "odoo-manager-next" / "package.json").read_text(encoding="utf-8")
        )

        self.assertEqual(package["version"], web.APP_VERSION)


class BackendStartupSecurityTests(unittest.TestCase):
    def test_missing_or_blank_token_stops_before_opening_a_socket(self):
        for token in ("", "   "):
            with (
                self.subTest(token=repr(token)),
                patch.object(web, "API_TOKEN", token),
                patch.object(web, "ManagerHTTPServer") as server,
            ):
                with self.assertRaisesRegex(SystemExit, "Jeton API absent"):
                    web.main()
                server.assert_not_called()


class OutputProgressTests(unittest.TestCase):
    """La barre d'avancement lit ce que les commandes longues écrivent."""

    def test_git_phases_drive_the_bar_without_filling_the_history(self):
        # Chaque phase repart de 0 % dans la sortie de Git ; bout à bout, elles ne reculent jamais.
        lines = [
            ("remote: Compressing objects:  45% (9/20)", True),
            ("Receiving objects:  17% (2451/14000), 12.00 MiB | 3.00 MiB/s", True),
            ("Receiving objects: 100% (14000/14000), 48.00 MiB | 3.00 MiB/s, done.", False),
            ("Resolving deltas:  60% (600/1000)", True),
            ("Updating files:  99% (1400/1416)", True),
            ("Filtering content:  20%", True),
        ]
        fractions = []
        for line, transient in lines:
            with self.subTest(line=line):
                progress = command_output.parse_output_progress(line)
                self.assertIsNotNone(progress)
                self.assertEqual(transient, progress["transient"])
                fractions.append(progress["fraction"])
        self.assertEqual(sorted(fractions[:5]), fractions[:5])
        self.assertAlmostEqual(0.75, fractions[2])
        self.assertTrue(all(0 <= fraction <= 1 for fraction in fractions))

    def test_manager_counters_drive_the_bar_and_stay_in_the_history(self):
        progress = command_output.parse_output_progress("Préparation des liens: 1200/1416")

        self.assertAlmostEqual(1200 / 1416, progress["fraction"])
        self.assertFalse(progress["transient"])

    def test_odoo_module_loading_drives_the_bar(self):
        progress = command_output.parse_output_progress(
            "2026-10-02 10:00:00,123 42 INFO demo odoo.modules.loading: Loading module sale (45/87)"
        )

        self.assertEqual({"index": 45, "total": 87, "transient": False}, progress)

    def test_ordinary_output_is_never_mistaken_for_progress(self):
        for line in (
            "Cloning into '/home/sdk/Odoo-projects/DEMO/odoo/addons-store/odoo_entreprise'...",
            "$ git clone --progress --depth 1 git@example.invalid:sudokeys/addons.git",
            "Code retour: 0",
            "Modules à ajouter (2) : sale, stock",
            "Dépôt récupéré en 42.0 s.",
            "Unpacking objects: 100% (12/12)",
        ):
            with self.subTest(line=line):
                self.assertIsNone(command_output.parse_output_progress(line))

    def test_rewritten_lines_feed_the_bar_only(self):
        job = job_queue.Job.__new__(job_queue.Job)
        job.lines, job.output, job.output_total = [], "", 0
        job.progress = job_progress.JobProgress(expected_seconds=10_000, clock=lambda: 0)
        job.control = Mock()

        job.add("Receiving objects:  17% (2451/14000)\n")
        job.add("Receiving objects: 100% (14000/14000), done.\n")
        job.add("Préparation des liens: 1200/1416\n")

        self.assertEqual(
            ["Receiving objects: 100% (14000/14000), done.", "Préparation des liens: 1200/1416"],
            job.lines,
        )
        # 1200/1416 de la seule tranche de l'action, plafonnée à 99 % avant la fin.
        self.assertEqual({"label": "Traitement en cours", "percent": 83}, job.progress.snapshot())


class ManagerErrorLogTests(unittest.TestCase):
    def test_error_log_is_persistent_redacted_and_clearable(self):
        with tempfile.TemporaryDirectory() as temporary:
            error_file = Path(temporary) / "errors.jsonl"
            with patch.object(web, "ERROR_LOG_PATH", error_file):
                web.record_manager_error(
                    "API POST /api/jobs",
                    "clone failed token=private-value",
                    details="https://user:password@example.test/repository.git",
                    project="DEMO",
                )
                snapshot = web.manager_errors_snapshot()
                self.assertEqual(len(snapshot["entries"]), 1)
                self.assertEqual(snapshot["entries"][0]["project"], "DEMO")
                self.assertNotIn("private-value", snapshot["entries"][0]["message"])
                self.assertNotIn("password@example", snapshot["entries"][0]["details"])

                web.clear_manager_errors()
                self.assertEqual(web.manager_errors_snapshot()["entries"], [])


class UnfinishedJobTests(unittest.TestCase):
    """Une action déjà en file ou en cours n'est pas lancée une seconde fois."""

    def setUp(self):
        patcher = patch("odoo_manager_core.job_queue.schedule_jobs")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.created = []

    def tearDown(self):
        with job_queue.JOBS_LOCK:
            for job in self.created:
                job_queue.JOBS.pop(job.id, None)

    def make_job(self, target, project, status="queued"):
        job = job_queue.Job(f"Supprimer {project}", target, (project,), project=project)
        job.status = status
        self.created.append(job)
        return job

    def test_returns_the_pending_job_of_the_same_project(self):
        existing = self.make_job(web.delete_project_job, "DEMO")

        self.assertIs(existing, job_queue.unfinished_job(web.delete_project_job, "DEMO"))

    def test_ignores_finished_jobs_other_projects_and_other_actions(self):
        self.make_job(web.delete_project_job, "DEMO", status="done")
        self.make_job(web.delete_project_job, "OTHER")
        self.make_job(web.install_socle_job, "DEMO")

        self.assertIsNone(job_queue.unfinished_job(web.delete_project_job, "DEMO"))


class ServerRuntimeTests(unittest.TestCase):
    def test_recognizes_address_in_use_on_supported_platforms(self):
        for error_number in (48, 98, 10048):
            with self.subTest(error_number=error_number):
                self.assertTrue(web.address_is_already_in_use(OSError(error_number, "port occupé")))

        self.assertFalse(web.address_is_already_in_use(OSError(2, "fichier absent")))


class DatabaseNameValidationTests(unittest.TestCase):
    def test_accepts_existing_odoo_database_name_with_hash(self):
        self.assertEqual(web.validate_db("sodial_recette#1"), "sodial_recette#1")
        self.assertEqual(web.validate_odoo_db("sodial_recette#1"), "sodial_recette#1")

    def test_accepts_unicode_spaces_and_punctuation_supported_by_postgresql(self):
        self.assertEqual(web.validate_db("recette été #1: test?"), "recette été #1: test?")

    def test_rejects_empty_name_and_control_characters(self):
        for name in ("", "base\nname", "base\tname", "base\x00name"):
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    web.validate_db(name)

    def test_new_database_rejects_unsafe_filestore_components(self):
        for name in (" base", "base ", ".", "..", "../base", "base\\test"):
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    web.validate_new_db(name)

    def test_rejects_names_over_postgresql_identifier_limit(self):
        with self.assertRaisesRegex(ValueError, "63 octets"):
            web.validate_db("é" * 32)

    @patch("odoo_manager_web.run_capture")
    @patch("odoo_manager_web.container_status", return_value="running")
    def test_database_name_is_passed_as_one_psql_argument(self, _status, run_capture):
        run_capture.return_value = (0, "base|installed|19.0")

        web.installed_modules("sodial_v19", "sodial_recette#1")

        command = run_capture.call_args.args[0]
        database_option = command.index("-d")
        self.assertEqual(command[database_option + 1], "sodial_recette#1")

    @patch("odoo_manager_web.run_capture")
    @patch("odoo_manager_web.container_status", return_value="running")
    def test_module_titles_come_from_the_database_in_french_when_translated(self, _status, run_capture):
        run_capture.return_value = (
            0,
            'sale|installed|18.0.1.2|f|{"en_US": "Sales", "fr_FR": "Ventes"}\n'
            'crm|uninstalled||t|{"en_US": "CRM"}\n'
            "account|installed|15.0.1.2|t|Invoicing | Billing\n"
            "base|installed|15.0.1.3|f\n",
        )

        states = web.installed_modules("demo", "demo")

        self.assertEqual("Ventes", states["sale"]["title"])
        self.assertEqual("CRM", states["crm"]["title"])
        self.assertEqual("Invoicing | Billing", states["account"]["title"])
        self.assertEqual("", states["base"]["title"])
        # Applications d'Odoo : la recherche les fait passer avant leurs modules complémentaires.
        self.assertEqual([True, False], [states["crm"]["application"], states["sale"]["application"]])

    def test_extracts_database_manager_error_from_html(self):
        content = """
            <section>
                <div class="alert alert-danger">
                    Database creation error: Access &amp; denied
                </div>
            </section>
        """

        self.assertEqual(
            web.extract_odoo_page_error(content),
            "Database creation error: Access & denied",
        )


class DatabaseRestoreTests(unittest.TestCase):
    platform = "linux"
    docker_desktop = False

    def test_json_reader_rejects_invalid_content_lengths(self):
        from types import SimpleNamespace

        for value in ("-1", "+1", "1.0", "１２"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "Content-Length"):
                web.Handler.read_json(SimpleNamespace(headers={"Content-Length": value}))

    def make_backup(self, root, include_dump=True, manifest="{}"):
        path = Path(root) / "backup.zip"
        with zipfile.ZipFile(path, "w") as archive:
            if include_dump:
                archive.writestr("dump.sql", "CREATE TABLE test(id integer);\n")
            archive.writestr("manifest.json", manifest)
            archive.writestr("filestore/ab/abcdef", b"attachment")
        return path

    def test_accepts_odoo_zip_backup_with_dump_and_filestore(self):
        with tempfile.TemporaryDirectory() as temporary:
            details = web.validate_odoo_backup_archive(self.make_backup(temporary))

        self.assertTrue(details["has_filestore"])
        self.assertTrue(details["has_manifest"])
        self.assertEqual(details["entries"], 3)

    def test_rejects_an_oversized_compressed_manifest(self):
        from odoo_manager_core.archives import MAX_BACKUP_MANIFEST_BYTES

        with tempfile.TemporaryDirectory() as temporary:
            path = self.make_backup(temporary, manifest=" " * (MAX_BACKUP_MANIFEST_BYTES + 1))
            with self.assertRaisesRegex(ValueError, "Manifeste.*volumineux"):
                web.validate_odoo_backup_archive(path)

    def test_reads_the_odoo_version_from_the_backup_manifest(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = self.make_backup(temporary, manifest='{"version": "15.0", "major_version": "15.0"}')
            details = web.validate_odoo_backup_archive(path)

        self.assertEqual(details["odoo_version"], "15.0")

    def test_reads_the_odoo_version_from_module_versions_when_the_manifest_leaves_it_empty(self):
        manifest = '{"version": "", "major_version": "", "modules": {"mail": "15.0.1.5", "studio_customization": null}}'
        with tempfile.TemporaryDirectory() as temporary:
            details = web.validate_odoo_backup_archive(self.make_backup(temporary, manifest=manifest))

        self.assertEqual(details["odoo_version"], "15.0")

    @patch("odoo_manager_web.project_odoo_version", return_value="19.0")
    def test_refuses_a_backup_from_another_odoo_version_than_the_project(self, _version):
        with self.assertRaisesRegex(ValueError, "Odoo 15.0, mais le projet genergies_v15 est en Odoo 19.0"):
            web.ensure_backup_matches_project_version("genergies_v15", {"odoo_version": "15.0"})

    @patch("odoo_manager_web.project_odoo_version", return_value="19.0")
    def test_accepts_a_backup_without_a_known_version(self, _version):
        web.ensure_backup_matches_project_version("genergies_v15", {"odoo_version": ""})
        web.ensure_backup_matches_project_version("genergies_v15", {"odoo_version": "19.0"})

    def test_rejects_zip_without_database_dump(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = self.make_backup(temporary, include_dump=False)
            with self.assertRaisesRegex(ValueError, "dump.sql"):
                web.validate_odoo_backup_archive(path)

    @patch("odoo_manager_web.http.client.HTTPConnection")
    def test_database_form_reaches_localhost_subdomain_through_loopback(self, connection_type):
        # Recette Windows : « getaddrinfo failed » en créant une base sur dev.DEMO_01.localhost.
        connection = Mock()
        connection.getresponse.return_value = Mock(status=303)
        connection_type.return_value = connection

        status, content = web.post_form_no_redirect(
            "http://dev.DEMO_01.localhost/web/database/create", {"name": "demo"}
        )

        self.assertEqual((303, ""), (status, content))
        connection_type.assert_called_once_with("127.0.0.1", None, timeout=240)
        method, target = connection.request.call_args.args
        self.assertEqual(("POST", "/web/database/create"), (method, target))
        # Traefik compare les noms d'hôte sans tenir compte de la casse.
        self.assertEqual("dev.demo_01.localhost", connection.request.call_args.kwargs["headers"]["Host"])
        self.assertEqual(b"name=demo", connection.request.call_args.kwargs["body"])
        connection.close.assert_called_once()

    @patch("odoo_manager_web.http.client.HTTPConnection")
    def test_database_form_reports_odoo_errors_and_unreachable_instances(self, connection_type):
        connection = Mock()
        response = Mock(status=500)
        response.read.return_value = b"Internal Server Error"
        connection.getresponse.return_value = response
        connection_type.return_value = connection
        with self.assertRaisesRegex(RuntimeError, r"refusé la demande \(code 500\) : Internal Server Error"):
            web.post_form_no_redirect("http://dev.demo.localhost/web/database/drop", {})

        # Odoo 20 : refus en HTTP 422, le message dans l'alerte d'une longue page HTML.
        response = Mock(status=422)
        response.read.return_value = (
            "<html><head>" + "<link rel='stylesheet' href='/x.css'/>" * 200 + "</head><body>"
            '<div class="alert alert-danger">Could not create database. Access Denied</div></body></html>'
        ).encode()
        connection.getresponse.return_value = response
        with self.assertRaisesRegex(
            RuntimeError, r"^Odoo a refusé la demande \(code 422\) : Could not create database\. Access Denied$"
        ):
            web.post_form_no_redirect("http://dev.demo.localhost/web/database/create", {})

        connection.request.side_effect = ConnectionRefusedError("refused")
        with self.assertRaisesRegex(RuntimeError, "ne répond pas sur dev.demo.localhost"):
            web.post_form_no_redirect("http://dev.demo.localhost/web/database/drop", {})

    def restore_service(self, free_bytes=500 * 1024**3):
        service = Mock()
        service.container_free_bytes.return_value = free_bytes
        service.docker_resources.return_value = (4 * 1024**3, 4)
        service.postgres_server_version.return_value = 160000
        service.load_database_dump.return_value = 0
        service.run_postgres_sql.return_value = ["361"]
        service.project_url.return_value = "http://dev.demo.localhost/"
        return service

    def run_restore(self, service, neutralize=True, databases=((), ("demo_restore",)), project_version=""):
        job = Mock()
        with tempfile.TemporaryDirectory() as temporary:
            path = self.make_backup(temporary)
            with (
                patch("odoo_manager_web.project_service", return_value=service),
                patch("odoo_manager_web.validate_project", return_value="DEMO"),
                patch("odoo_manager_web.project_odoo_version", return_value=project_version),
                patch("odoo_manager_web.list_databases_for", side_effect=[list(item) for item in databases]),
                patch("odoo_manager_web.module_dependency_graph", return_value={}),
                patch("odoo_manager_web.remember_database_arrival") as arrival,
                patch("odoo_manager_web.invalidate_overview_databases"),
                patch("odoo_manager_web.clear_project_module_cache"),
                patch("odoo_manager_web.drop_partial_database") as drop,
                patch("odoo_manager_web.platform_id", return_value=self.platform),
                patch("odoo_manager_web.performance.running_in_wsl", return_value=False),
                patch("odoo_manager_web.uses_docker_desktop_on_linux", return_value=self.docker_desktop),
            ):
                try:
                    web.restore_database_job(job, "DEMO", path, "backup.zip", "demo_restore", True, neutralize)
                    error = None
                except Exception as exc:
                    error = exc
                backup_left = path.exists()
        return job, error, backup_left, arrival, drop

    def test_restart_failure_keeps_the_neutralization_result(self):
        for mode, expected in (("native", "verified"), ("partial", "partial"), (None, "unknown")):
            with self.subTest(mode=mode):
                service = self.restore_service()
                service.run_odoo_neutralize_command.side_effect = web.NeutralizationRestartError(
                    mode, "HTTP indisponible"
                )
                job, error, _backup_left, _arrival, _drop = self.run_restore(service)
                self.assertIsInstance(error, web.NeutralizationRestartError)
                self.assertEqual(
                    {
                        "kind": "database_restore",
                        "database": "demo_restore",
                        "neutralization": expected,
                        "restart": "failed",
                    },
                    job.result,
                )
                service.install_python_package.assert_not_called()

    def test_restore_loads_the_dump_in_postgres_without_going_through_odoo(self):
        service = self.restore_service()

        job, error, backup_left, arrival, drop = self.run_restore(service)

        self.assertIsNone(error)
        self.assertFalse(backup_left)
        service.start_project_containers.assert_called_once_with("DEMO", log=job.add)
        # Les liens des e-mails (invitation au portail) mènent au projet, pas à localhost:8069.
        self.assertIn(
            call("DEMO", "demo_restore", database_restore.restored_urls_sql("http://dev.demo.localhost")),
            service.run_postgres_sql.call_args_list,
        )
        service.stop_odoo_server.assert_called_once_with("DEMO", log=job.add)
        service.create_restore_database.assert_called_once_with("DEMO", "demo_restore", {}, log=job.add)
        loading = service.load_database_dump.call_args.kwargs
        self.assertIn("maintenance_work_mem=512MB", loading["options"])
        self.assertIn("max_parallel_maintenance_workers=2", loading["options"])
        # Tables chargées déjà figées ; index et contraintes à deux sessions sur ce disque (4 processeurs).
        self.assertTrue(loading["freeze"])
        self.assertEqual(2, loading["post_data_sessions"])
        self.assertIn("maintenance_work_mem=256MB", loading["post_data_options"])
        self.assertIn("max_parallel_maintenance_workers=1", loading["post_data_options"])
        service.restore_filestore.assert_called_once()
        executed = [call.args[2] for call in service.run_postgres_sql.call_args_list]
        self.assertTrue(any("database.uuid" in sql for sql in executed))
        self.assertTrue(any("UPDATE ir_cron SET active = false" in sql for sql in executed))
        # Avant qu'Odoo n'ouvre la base : la copie ne doit pas pouvoir interroger la banque.
        self.assertTrue(any("UPDATE account_online_link SET client_id" in sql for sql in executed))
        service.ensure_python_dependencies.assert_called_once()
        service.run_odoo_neutralize_command.assert_called_once_with("DEMO", "demo_restore", log=ANY)
        # La neutralisation redémarre elle-même le serveur Odoo.
        service.start_odoo_server.assert_not_called()
        arrival.assert_called_once_with(job, "DEMO", "demo_restore", "restored")
        drop.assert_not_called()

    def test_restore_on_macos_builds_indexes_with_a_single_session(self):
        service = self.restore_service()
        self.platform = "macos"

        _job, error, _backup_left, _arrival, _drop = self.run_restore(service)

        self.assertIsNone(error)
        loading = service.load_database_dump.call_args.kwargs
        self.assertEqual(1, loading["post_data_sessions"])
        self.assertTrue(loading["freeze"])

    def test_restore_on_linux_docker_desktop_builds_indexes_with_a_single_session(self):
        service = self.restore_service()
        self.docker_desktop = True

        _job, error, _backup_left, _arrival, _drop = self.run_restore(service)

        self.assertIsNone(error)
        self.assertEqual(1, service.load_database_dump.call_args.kwargs["post_data_sessions"])

    def test_restore_without_neutralization_restarts_odoo_normally(self):
        service = self.restore_service()

        job, error, _backup_left, _arrival, _drop = self.run_restore(service, neutralize=False)

        self.assertIsNone(error)
        executed = [call.args[2] for call in service.run_postgres_sql.call_args_list]
        self.assertFalse(any("ir_cron" in sql for sql in executed))
        service.run_odoo_neutralize_command.assert_not_called()
        service.start_odoo_server.assert_called_once_with("DEMO", log=job.add)

    def test_restore_is_refused_before_anything_when_the_disk_is_too_small(self):
        service = self.restore_service(free_bytes=1024**3)

        _job, error, backup_left, _arrival, _drop = self.run_restore(service, databases=((),))

        self.assertRegex(str(error), "Espace disque insuffisant")
        self.assertFalse(backup_left)
        service.stop_odoo_server.assert_not_called()
        service.create_restore_database.assert_not_called()

    def test_an_interrupted_load_removes_the_partial_database_and_restarts_odoo(self):
        service = self.restore_service()
        service.load_database_dump.side_effect = RuntimeError("Le chargement de la base s'est arrêté avant la fin")

        job, error, backup_left, arrival, drop = self.run_restore(service, databases=((),))

        self.assertRegex(str(error), "avant la fin")
        self.assertFalse(backup_left)
        drop.assert_called_once_with(job, "DEMO", "demo_restore")
        service.start_odoo_server.assert_called_once_with("DEMO", log=job.add)
        arrival.assert_not_called()

    def test_a_failed_neutralization_keeps_the_database_but_says_it_is_not_neutralized(self):
        service = self.restore_service()
        service.run_odoo_neutralize_command.side_effect = RuntimeError("La neutralisation Odoo a échoué.")

        _job, error, _backup_left, _arrival, drop = self.run_restore(service)

        self.assertIsInstance(error, web.OdooError)
        self.assertRegex(str(error), "crons métier, serveurs de messagerie et synchronisation bancaire désactivés")
        drop.assert_not_called()

    def test_a_database_of_another_odoo_version_is_removed_before_odoo_opens_it(self):
        # Recette : sauvegarde Sudokeys d'Odoo 18 sans manifest.json, restaurée dans un projet 17.0.
        service = self.restore_service()
        service.run_postgres_sql.side_effect = lambda _project, _db, sql: (
            ["18.0.1.3"] if sql == database_restore.BASE_VERSION_SQL else ["361"]
        )

        job, error, backup_left, arrival, drop = self.run_restore(service, project_version="17.0")

        self.assertIsInstance(error, ValueError)
        self.assertRegex(str(error), r"vient d'Odoo 18\.0, mais le projet DEMO est en Odoo 17\.0")
        drop.assert_called_once_with(job, "DEMO", "demo_restore")
        self.assertFalse(backup_left)
        service.run_odoo_neutralize_command.assert_not_called()
        service.start_odoo_server.assert_called_once_with("DEMO", log=job.add)
        arrival.assert_not_called()

    def test_a_database_of_the_project_version_is_restored(self):
        service = self.restore_service()
        service.run_postgres_sql.side_effect = lambda _project, _db, sql: (
            ["17.0.1.3"] if sql == database_restore.BASE_VERSION_SQL else ["361"]
        )

        _job, error, _backup_left, _arrival, drop = self.run_restore(service, project_version="17.0")

        self.assertIsNone(error)
        drop.assert_not_called()

    @patch("odoo_manager_web.list_databases_for", return_value=["postgres", "demo_restore"])
    @patch("odoo_manager_web.project_service")
    @patch("odoo_manager_web.validate_project", return_value="DEMO")
    def test_existing_database_can_be_neutralized(
        self,
        _validate_project,
        project_service,
        _list_databases,
    ):
        job = Mock()

        web.neutralize_database_job(job, "DEMO", "demo_restore")

        project_service.return_value.run_odoo_neutralize_command.assert_called_once_with(
            "DEMO",
            "demo_restore",
            log=job.add,
        )


class PostgreSqlConsoleTests(unittest.TestCase):
    @patch("odoo_manager_web.open_terminal_command")
    @patch("odoo_manager_web.docker_command")
    @patch("odoo_manager_web.list_databases_for", return_value=["postgres", "sodial_recette#1"])
    @patch("odoo_manager_web.container_status", return_value="running")
    @patch("odoo_manager_web.validate_project", return_value="sodial_v19")
    def test_opens_psql_for_selected_odoo_database(
        self,
        _validate_project,
        _container_status,
        _list_databases,
        docker_command,
        open_terminal,
    ):
        docker_command.return_value = ["docker", "exec", "-it", "postgresql-sodial_v19", "psql"]
        open_terminal.return_value = Mock(ok=True, message="Terminal ouvert.")

        result = web.open_postgresql_console("sodial_v19", "sodial_recette#1")

        self.assertTrue(result["ok"])
        docker_command.assert_called_once_with(
            web.SETTINGS,
            "exec",
            "-it",
            "postgresql-sodial_v19",
            "psql",
            "-U",
            "postgres",
            "-d",
            "sodial_recette#1",
        )
        open_terminal.assert_called_once()

    @patch("odoo_manager_web.validate_project", return_value="sodial_v19")
    def test_rejects_postgres_system_database(self, _validate_project):
        with self.assertRaisesRegex(ValueError, "base système postgres"):
            web.open_postgresql_console("sodial_v19", "postgres")

    @patch("odoo_manager_web.list_databases_for", return_value=["postgres", "other_database"])
    @patch("odoo_manager_web.container_status", return_value="running")
    @patch("odoo_manager_web.validate_project", return_value="sodial_v19")
    def test_rejects_unknown_odoo_database(self, _validate_project, _container_status, _list_databases):
        with self.assertRaisesRegex(ValueError, "n'existe plus"):
            web.open_postgresql_console("sodial_v19", "missing_database")


class JobResourceTests(unittest.TestCase):
    def setUp(self):
        with job_queue.JOBS_LOCK:
            self.previous_jobs = job_queue.JOBS.copy()
            self.previous_next_job_id = job_queue.NEXT_JOB_ID
            job_queue.JOBS.clear()
            job_queue.NEXT_JOB_ID = 1

    def tearDown(self):
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            with job_queue.JOBS_LOCK:
                if not any(job.status == "running" for job in job_queue.JOBS.values()):
                    break
            time.sleep(0.01)
        with job_queue.JOBS_LOCK:
            job_queue.JOBS.clear()
            job_queue.JOBS.update(self.previous_jobs)
            job_queue.NEXT_JOB_ID = self.previous_next_job_id

    def wait_for(self, job):
        deadline = time.monotonic() + 2
        while job.status == "running" and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertNotEqual(job.status, "running")

    def test_completed_job_releases_target_arguments_and_thread(self):
        payload = b"zip-content" * 1000
        job = job_queue.Job("Import test", lambda _job, _payload: None, (payload,))

        self.wait_for(job)

        self.assertEqual(job.args, ())
        self.assertIsNone(job.target)
        self.assertIsNone(job.thread)

    def test_completed_job_history_is_bounded(self):
        for index in range(job_queue.MAX_RETAINED_JOBS + 5):
            job = job_queue.Job(f"Job {index}", lambda _job: None)
            self.wait_for(job)

        with job_queue.JOBS_LOCK:
            self.assertLessEqual(len(job_queue.JOBS), job_queue.MAX_RETAINED_JOBS)

    def test_compact_job_snapshot_only_includes_selected_output(self):
        first = job_queue.Job("First", lambda job: job.add("first output"))
        second = job_queue.Job("Second", lambda job: job.add("second output"), project="DEMO")
        self.wait_for(first)
        self.wait_for(second)

        snapshot = job_queue.jobs_snapshot(detail_job_id=second.id, compact=True)
        by_id = {job["id"]: job for job in snapshot}

        self.assertEqual(by_id[first.id]["lines"], [])
        self.assertEqual(by_id[first.id]["output"], "")
        self.assertEqual(by_id[second.id]["project"], "DEMO")
        self.assertEqual(by_id[second.id]["lines"], ["second output"])
        self.assertIn("second output", by_id[second.id]["output"])

    def test_snapshot_keeps_old_active_and_requested_jobs(self):
        with patch.object(job_queue, "schedule_jobs"):
            active = job_queue.Job("Active", lambda _job: None)
            requested = job_queue.Job("Requested", lambda _job: None)
            with job_queue.JOBS_LOCK:
                active.status = "running"
                requested.status = "done"
            for index in range(35):
                job = job_queue.Job(str(index), lambda _job: None)
                with job_queue.JOBS_LOCK:
                    job.status = "done"
            snapshot = job_queue.jobs_snapshot(detail_job_id=requested.id, compact=True)
            ids = {item["id"] for item in snapshot}
            self.assertIn(active.id, ids)
            self.assertIn(requested.id, ids)
            self.assertEqual(32, len(snapshot))
            with job_queue.JOBS_LOCK:
                active.status = "done"

    def test_detail_job_output_can_be_fetched_incrementally(self):
        job = job_queue.Job("Stream", lambda current: [current.add(f"ligne {index}") for index in range(3)])
        self.wait_for(job)
        full = job_queue.jobs_snapshot(detail_job_id=job.id, compact=True)[0]
        self.assertEqual(0, full["output_from"])
        self.assertEqual(len(full["output"]), full["output_total"])

        job.add("ligne 3")
        delta = job_queue.jobs_snapshot(detail_job_id=job.id, compact=True, output_from=full["output_total"])[0]

        self.assertEqual("ligne 3\n", delta["output"])
        self.assertEqual(full["output_total"], delta["output_from"])
        self.assertEqual([], delta["lines"])
        self.assertEqual("ligne 3", delta["last_line"])
        self.assertEqual(full["output"] + delta["output"], job.output)

    def test_incremental_request_outside_retained_window_returns_full_output(self):
        job = job_queue.Job("Long", lambda current: None)
        self.wait_for(job)
        for index in range(30_000):
            job.add(f"2026-09-15 INFO odoo.modules.loading: ligne {index}")

        self.assertLessEqual(len(job.lines), job_queue.JOB_LINES_LIMIT * 2)
        self.assertLessEqual(len(job.output), job_queue.JOB_OUTPUT_LIMIT * 2)
        snapshot = job_queue.jobs_snapshot(detail_job_id=job.id, compact=True, output_from=10)[0]

        self.assertEqual(0, snapshot["output_from"])
        self.assertEqual(job_queue.JOB_OUTPUT_LIMIT, len(snapshot["output"]))
        self.assertEqual(job_queue.JOB_LINES_LIMIT, len(snapshot["lines"]))
        self.assertTrue(snapshot["output"].endswith("ligne 29999\n"))

    def test_job_snapshot_exposes_one_global_percent_while_running(self):
        release = threading.Event()

        def work(_job):
            job_progress.span("Création de la base", end=50, expected=10_000)
            job_progress.measure(1, 2)
            release.wait(5)

        job = job_queue.Job("Progress", work)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            snapshot = job_queue.jobs_snapshot(detail_job_id=job.id, compact=True)[0]
            if snapshot["progress"] and snapshot["progress"]["label"] == "Création de la base":
                break
            time.sleep(0.01)
        release.set()
        self.wait_for(job)

        self.assertEqual("Création de la base", snapshot["progress"]["label"])
        self.assertGreaterEqual(snapshot["progress"]["percent"], 25)
        self.assertLess(snapshot["progress"]["percent"], 50)
        self.assertIsNone(job_queue.jobs_snapshot(detail_job_id=job.id, compact=True)[0]["progress"])

    @patch("odoo_manager_web.record_manager_error")
    def test_failed_job_exposes_business_error_without_traceback(self, _record_error):
        def reject_authentication(_job):
            raise RuntimeError("RIKA a refusé l'authentification. Vérifie tes identifiants.")

        job = job_queue.Job("Créer le projet sodial_dev", reject_authentication, project="sodial_dev")
        self.wait_for(job)

        snapshot = job_queue.jobs_snapshot(detail_job_id=job.id, compact=True)[0]
        self.assertEqual(snapshot["status"], "error")
        self.assertEqual(
            snapshot["error_message"],
            "Erreur du gestionnaire : RIKA a refusé l'authentification. Vérifie tes identifiants.",
        )
        self.assertNotIn("Traceback", snapshot["error_message"])

    @patch("odoo_manager_web.record_manager_error")
    def test_failed_job_labels_errors_reported_by_odoo(self, _record_error):
        def odoo_failure(_job):
            raise web.OdooError("La commande Odoo a échoué avec le code 255. ParseError")

        job = job_queue.Job("Installer sodial_stock", odoo_failure, project="sodial")
        self.wait_for(job)

        snapshot = job_queue.jobs_snapshot(detail_job_id=job.id, compact=True)[0]
        self.assertTrue(snapshot["error_message"].startswith("Erreur d'Odoo"))
        self.assertIn("pas le gestionnaire", snapshot["error_message"])
        self.assertIn("La commande Odoo a échoué avec le code 255.", snapshot["error_message"])


class JobHistoryTests(unittest.TestCase):
    def setUp(self):
        with job_queue.JOBS_LOCK:
            self.previous_jobs = job_queue.JOBS.copy()
            self.previous_next_job_id = job_queue.NEXT_JOB_ID
            job_queue.JOBS.clear()
            job_queue.NEXT_JOB_ID = 1
        # L'action enregistre son historique juste après sa fin, dans son propre fil : sur un poste lent,
        # le fichier peut encore s'écrire quand le dossier est supprimé (« Directory not empty »).
        self.sandbox = tempfile.TemporaryDirectory(prefix="odoo-manager-jobs-", ignore_cleanup_errors=True)
        self.history = Path(self.sandbox.name) / "jobs.json"
        self.history_patch = patch.object(job_queue, "JOB_HISTORY_PATH", None)
        self.history_patch.start()

    def tearDown(self):
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            with job_queue.JOBS_LOCK:
                if not any(job.status in job_queue.JOB_UNFINISHED_STATUSES for job in job_queue.JOBS.values()):
                    break
            time.sleep(0.01)
        self.history_patch.stop()
        with job_queue.JOBS_LOCK:
            job_queue.JOBS.clear()
            job_queue.JOBS.update(self.previous_jobs)
            job_queue.NEXT_JOB_ID = self.previous_next_job_id
        self.sandbox.cleanup()

    def wait_for(self, job):
        deadline = time.monotonic() + 2
        while job.status in job_queue.JOB_UNFINISHED_STATUSES and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertNotIn(job.status, job_queue.JOB_UNFINISHED_STATUSES)

    def wait_until_saved(self, job):
        """La fin d'action est enregistrée juste après le changement de statut, dans le fil de l'action."""
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            try:
                saved = json.loads(self.history.read_text(encoding="utf-8"))["jobs"]
            except (OSError, ValueError):
                saved = []
            record = next((item for item in saved if item["id"] == job.id), None)
            if record and record["status"] not in job_queue.JOB_UNFINISHED_STATUSES:
                return record
            time.sleep(0.01)
        self.fail(f"Action {job.id} jamais enregistrée comme terminée.")

    def forget_jobs(self):
        with job_queue.JOBS_LOCK:
            job_queue.JOBS.clear()
            job_queue.NEXT_JOB_ID = 1

    def test_finished_jobs_survive_a_restart(self):
        job_queue.load_job_history(self.history)
        job = job_queue.Job("Démarrer DEMO", lambda job: job.add("conteneurs démarrés"), project="DEMO")
        self.wait_until_saved(job)
        self.forget_jobs()

        self.assertEqual(job_queue.load_job_history(self.history), 1)

        restored = job_queue.JOBS[job.id]
        self.assertEqual((restored.title, restored.project, restored.status), ("Démarrer DEMO", "DEMO", "done"))
        self.assertIn("conteneurs démarrés", restored.output)
        self.assertEqual(restored.lines[-1], "conteneurs démarrés")
        self.assertGreater(job_queue.NEXT_JOB_ID, job.id)

    def test_job_running_when_the_manager_stopped_is_restored_as_interrupted(self):
        record = {"id": 7, "title": "Mettre à jour", "status": "running", "started_at": "2026-09-25 10:00:00"}
        self.history.write_text(json.dumps({"version": 1, "jobs": [record]}), encoding="utf-8")

        job_queue.load_job_history(self.history)

        restored = job_queue.JOBS[7]
        self.assertEqual(restored.status, "error")
        self.assertEqual(restored.error_message, job_queue.JOB_INTERRUPTED_MESSAGE)
        self.assertFalse(job_queue.job_cancel_payload(restored)["cancellable"])
        self.assertEqual(job_queue.NEXT_JOB_ID, 8)
        # L'interruption est réécrite : un second redémarrage ne la relit pas « en cours ».
        saved = json.loads(self.history.read_text(encoding="utf-8"))["jobs"]
        self.assertEqual(saved[0]["status"], "error")

    def test_unreadable_history_starts_empty(self):
        self.history.write_text("{pas du json", encoding="utf-8")

        with patch("traceback.print_exc"):
            self.assertEqual(job_queue.load_job_history(self.history), 0)

        self.assertEqual(job_queue.JOBS, {})

    def test_cleared_history_is_saved(self):
        job_queue.load_job_history(self.history)
        job = job_queue.Job("Arrêter DEMO", lambda _job: None, project="DEMO")
        self.wait_until_saved(job)

        job_queue.clear_jobs_history()

        self.assertEqual(json.loads(self.history.read_text(encoding="utf-8"))["jobs"], [])

    def test_project_clear_removes_only_confirmed_finished_jobs(self):
        from types import SimpleNamespace

        with job_queue.JOBS_LOCK:
            job_queue.JOBS.update(
                {
                    1: SimpleNamespace(project="DEMO", status="done"),
                    2: SimpleNamespace(project="OTHER", status="done"),
                    3: SimpleNamespace(project="DEMO", status="running"),
                    4: SimpleNamespace(project="DEMO", status="done"),
                }
            )
        with patch.object(job_queue, "persist_job_history"), patch.object(job_queue, "notify_jobs_changed"):
            job_queue.clear_jobs_history(project="DEMO", job_ids={1, 2, 3})
        with job_queue.JOBS_LOCK:
            self.assertEqual({2, 3, 4}, set(job_queue.JOBS))
            job_queue.JOBS.clear()

    def test_project_clear_endpoint_requires_ids_and_scopes_them(self):
        from types import SimpleNamespace

        request = SimpleNamespace(
            param=lambda _name: "DEMO", handler=SimpleNamespace(read_json=lambda: {"ids": [1, 2]})
        )
        with (
            patch.object(web, "validate_project", return_value="DEMO"),
            patch.object(web, "clear_jobs_history") as clear,
        ):
            web.clear_project_jobs_view(request)
            clear.assert_called_once_with(project="DEMO", job_ids={1, 2})
            request.handler.read_json = lambda: {}
            with self.assertRaises(ValueError):
                web.clear_project_jobs_view(request)

    def test_saved_output_keeps_the_end_of_long_actions(self):
        job_queue.load_job_history(self.history)
        job = job_queue.Job("Longue sortie", lambda job: [job.add(f"ligne {index:06d}") for index in range(5000)])
        saved = self.wait_until_saved(job)["output"]

        self.assertLessEqual(len(saved), job_queue.JOB_HISTORY_OUTPUT_LIMIT)
        self.assertTrue(saved.endswith("ligne 004999\n"))

    def test_job_output_signals_a_change(self):
        job_queue.JOBS_CHANGED.clear()
        job = job_queue.Job("Signal", lambda _job: None)
        self.wait_for(job)
        job_queue.JOBS_CHANGED.clear()

        job.add("nouvelle ligne")

        self.assertTrue(job_queue.JOBS_CHANGED.is_set())


class EventWatchCostTests(unittest.TestCase):
    def setUp(self):
        web.invalidate_overview_databases()
        self.addCleanup(web.invalidate_overview_databases)

    @patch("odoo_manager_web.list_databases_for")
    def test_event_database_list_is_cached_but_empty_results_are_retried(self, list_databases):
        list_databases.side_effect = [[], ["demo"], ["demo", "other"], ["demo", "other"]]

        self.assertEqual([], web.overview_databases_by_project(["DEMO"], max_age=30)["DEMO"])
        self.assertEqual(["demo"], web.overview_databases_by_project(["DEMO"], max_age=30)["DEMO"])
        self.assertEqual(["demo"], web.overview_databases_by_project(["DEMO"], max_age=30)["DEMO"])
        self.assertEqual(2, list_databases.call_count)

        web.invalidate_overview_databases("DEMO")
        self.assertEqual(["demo", "other"], web.overview_databases_by_project(["DEMO"], max_age=30)["DEMO"])
        self.assertEqual(
            ["demo", "other"], web.overview_databases_by_project(["DEMO"])["DEMO"], "sans max_age, lecture directe"
        )

    @patch("odoo_manager_web.list_databases_for")
    def test_overview_probes_running_projects_in_parallel_and_skips_cached_ones(self, list_databases):
        # Chaque sonde attend que toutes les autres aient démarré : en série, la barrière expirerait.
        barrier = threading.Barrier(3, timeout=5)

        def probe(project, check_container=True):
            barrier.wait()
            return [project.lower()]

        list_databases.side_effect = probe
        web.OVERVIEW_DATABASES_CACHE["CACHED"] = (time.monotonic(), ["cached"])

        result = web.overview_databases_by_project(["A", "B", "CACHED", "C"], max_age=30)

        self.assertEqual({"A": ["a"], "B": ["b"], "CACHED": ["cached"], "C": ["c"]}, result)
        self.assertEqual({"A", "B", "C"}, {call.args[0] for call in list_databases.call_args_list})

    def test_mobile_access_opens_only_the_project_on_the_wifi_address(self):
        job = Mock()
        with (
            patch.object(web, "validate_project", return_value="DEMO"),
            patch.object(web, "docker_status", return_value={"running": True}),
            patch.object(
                web, "container_status", side_effect=lambda name: "running" if name == "odoo-DEMO" else "absent"
            ),
            patch.object(web.iot_box, "local_ip", return_value="192.168.1.20"),
            patch.object(web, "host_port_in_use", return_value=False) as port_in_use,
            patch.object(web, "docker_command", side_effect=lambda _settings, *args: list(args)),
            patch.object(web, "run_stream", return_value=0) as run_stream,
        ):
            web.start_mobile_access_job(job, "DEMO")

        port_in_use.assert_called_once_with(8069, host="192.168.1.20")

        command = run_stream.call_args.args[1]
        self.assertIn("192.168.1.20:8069:8069", command)
        self.assertIn("MOBILE_NGINX_CONF", command[command.index("--env") + 1])
        # Gardé à l'arrêt pour « Repasser en ligne », mais jamais relancé seul.
        self.assertNotIn("--rm", command)
        self.assertNotIn("--restart", command)

    def test_a_relay_from_an_older_version_is_replaced(self):
        with (
            patch.object(web, "validate_project", return_value="DEMO"),
            patch.object(web, "docker_status", return_value={"running": True}),
            patch.object(web, "container_status", return_value="running"),
            patch.object(web.iot_box, "local_ip", return_value="192.168.1.20"),
            patch.object(web, "mobile_access_owner", return_value=("DEMO", "http://192.168.1.20:8069/", "")),
            patch.object(web, "host_port_in_use", return_value=False),
            patch.object(web, "docker_command", side_effect=lambda _settings, *args: list(args)),
            patch.object(web, "run_stream", return_value=0) as run_stream,
        ):
            web.start_mobile_access_job(Mock(), "DEMO")

        self.assertEqual(["rm", "--force", "mobile-access"], run_stream.call_args_list[0].args[1])
        self.assertEqual("run", run_stream.call_args_list[1].args[1][0])

    def test_mobile_access_explains_a_machine_without_network(self):
        with (
            patch.object(web, "validate_project", return_value="DEMO"),
            patch.object(web, "docker_status", return_value={"running": True}),
            patch.object(web, "container_status", return_value="running"),
            patch.object(web.iot_box, "local_ip", return_value=""),
            patch.object(web, "run_stream") as run_stream,
        ):
            with self.assertRaisesRegex(RuntimeError, "Wi-Fi"):
                web.start_mobile_access_job(Mock(), "DEMO")
        run_stream.assert_not_called()

    def test_offline_test_address_is_published_on_this_machine_only(self):
        with (
            patch.object(web, "validate_project", return_value="DEMO"),
            patch.object(web, "docker_status", return_value={"running": True}),
            patch.object(
                web, "container_status", side_effect=lambda name: "running" if name == "odoo-DEMO" else "absent"
            ),
            patch.object(web, "host_port_in_use", return_value=False),
            patch.object(web, "docker_command", side_effect=lambda _settings, *args: list(args)),
            patch.object(web, "run_stream", return_value=0) as run_stream,
        ):
            web.start_offline_test_job(Mock(), "DEMO")

        command = run_stream.call_args.args[1]
        self.assertIn("127.0.0.1:8070:8069", command)
        self.assertIn("odoo-manager.mobile.url=http://localhost:8070/", command)

    def test_going_offline_stops_only_this_project_relays_and_leaves_odoo_running(self):
        owners = {"offline-test": ("DEMO", "", ""), "mobile-access": ("OTHER", "", "")}
        with (
            patch.object(web, "validate_project", return_value="DEMO"),
            patch.object(web, "container_status", return_value="running"),
            patch.object(web, "mobile_access_owner", side_effect=owners.get),
            patch.object(web, "docker_command", side_effect=lambda _settings, *args: list(args)),
            patch.object(web, "run_stream", return_value=0) as run_stream,
        ):
            web.set_offline_job(Mock(), "DEMO")

        run_stream.assert_called_once()
        self.assertEqual(["stop", "--time", "0", "offline-test"], run_stream.call_args.args[1])

    def test_going_back_online_restarts_the_stopped_relays(self):
        with (
            patch.object(web, "validate_project", return_value="DEMO"),
            patch.object(web, "container_status", return_value="exited"),
            patch.object(web, "mobile_access_owner", return_value=("DEMO", "", "")),
            patch.object(web, "docker_command", side_effect=lambda _settings, *args: list(args)),
            patch.object(web, "run_stream", return_value=0) as run_stream,
        ):
            web.set_online_job(Mock(), "DEMO")

        self.assertEqual(["start", "offline-test", "mobile-access"], run_stream.call_args.args[1])

    def test_odoo_server_state_is_cached_but_an_unanswered_docker_is_retried(self):
        web.invalidate_overview_odoo_servers()
        self.addCleanup(web.invalidate_overview_odoo_servers)
        service = Mock()
        service.odoo_server_state.side_effect = ["unknown", "exited:1", "running"]

        with patch.object(web, "project_service", return_value=service):
            self.assertEqual("unknown", web.overview_odoo_servers(["DEMO"], max_age=15)["DEMO"])
            self.assertEqual("stopped", web.overview_odoo_servers(["DEMO"], max_age=15)["DEMO"])
            self.assertEqual("stopped", web.overview_odoo_servers(["DEMO"], max_age=15)["DEMO"])
            self.assertEqual(2, service.odoo_server_state.call_count)

            web.on_docker_event("container start odoo-DEMO")
            self.assertEqual("running", web.overview_odoo_servers(["DEMO"], max_age=15)["DEMO"])

        service.odoo_server_state.assert_called_with("odoo-DEMO")

    def test_a_container_without_odoo_process_is_reported_as_stopped(self):
        service = Mock()
        service.odoo_server_state.return_value = "absent"
        with patch.object(web, "project_service", return_value=service):
            self.assertEqual("stopped", web.odoo_server_status("DEMO"))

    @patch("odoo_manager_web.overview_databases_by_project", return_value={"ON": [], "BROKEN": []})
    @patch("odoo_manager_web.detected_traefik", return_value={"http_port": 80})
    @patch("odoo_manager_web.project_dirs", return_value=["ON", "BROKEN", "OFF"])
    def test_overview_tells_a_started_container_from_a_running_odoo_server(self, *_mocks):
        statuses = {
            "odoo-ON": "running",
            "postgresql-ON": "running",
            "odoo-BROKEN": "running",
            "postgresql-BROKEN": "running",
            "odoo-OFF": "exited",
            "postgresql-OFF": "exited",
        }
        servers = {"ON": "running", "BROKEN": "stopped"}
        with (
            patch.object(web, "container_statuses", side_effect=lambda names: {name: statuses[name] for name in names}),
            patch.object(web, "odoo_server_status", side_effect=servers.__getitem__) as server_status,
        ):
            payload = web.overview({"running": True, "message": ""})

        by_name = {project["name"]: project for project in payload["projects"]}
        self.assertEqual("running", by_name["BROKEN"]["odoo_status"])
        self.assertEqual("stopped", by_name["BROKEN"]["odoo_server"])
        self.assertEqual("running", by_name["ON"]["odoo_server"])
        self.assertIsNone(by_name["OFF"]["odoo_server"])
        self.assertEqual({"ON", "BROKEN"}, {call.args[0] for call in server_status.call_args_list})

    def test_the_odoo_server_route_reads_the_state_without_the_cache(self):
        web.invalidate_overview_odoo_servers()
        self.addCleanup(web.invalidate_overview_odoo_servers)
        web.OVERVIEW_ODOO_SERVERS_CACHE["DEMO"] = (time.monotonic(), "running")
        request = RouteRequest(None, {"project": "DEMO"}, {})
        with (
            patch.object(web, "validate_project", side_effect=lambda project: project),
            patch.object(web, "container_statuses", return_value={"odoo-DEMO": "running"}),
            patch.object(web, "odoo_server_status", return_value="stopped"),
        ):
            payload = web.project_odoo_server_payload(request)

        self.assertEqual({"project": "DEMO", "odoo_status": "running", "odoo_server": "stopped"}, payload)
        self.assertEqual("stopped", web.cached_overview_odoo_server("DEMO", 15))

    def test_the_odoo_server_route_does_not_probe_a_stopped_container(self):
        request = RouteRequest(None, {"project": "DEMO"}, {})
        with (
            patch.object(web, "validate_project", side_effect=lambda project: project),
            patch.object(web, "container_statuses", return_value={"odoo-DEMO": "exited"}),
            patch.object(web, "odoo_server_status") as server_status,
        ):
            payload = web.project_odoo_server_payload(request)

        self.assertIsNone(payload["odoo_server"])
        server_status.assert_not_called()

    @patch("odoo_manager_web.wsl_executable_available", return_value=True)
    def test_wsl_shell_detection_is_not_relaunched_for_every_module_listing(self, detect):
        web.WSL_SHELL_AVAILABILITY.clear()
        self.addCleanup(web.WSL_SHELL_AVAILABILITY.clear)

        for _ in range(5):
            self.assertTrue(web.wsl_shell_available("Ubuntu"))

        detect.assert_called_once_with("sh", "Ubuntu")

    @patch("odoo_manager_web.wsl_executable_available", side_effect=[False, True, True])
    def test_missing_wsl_is_not_cached_so_a_later_install_or_mock_is_seen(self, detect):
        web.WSL_SHELL_AVAILABILITY.clear()
        self.addCleanup(web.WSL_SHELL_AVAILABILITY.clear)

        self.assertFalse(web.wsl_shell_available(""))
        self.assertTrue(web.wsl_shell_available(""))
        self.assertTrue(web.wsl_shell_available(""))
        self.assertEqual(2, detect.call_count)

    @patch("odoo_manager_web.module_import_roots", return_value=[])
    @patch("odoo_manager_web.wsl_execution_path", side_effect=lambda path, _distribution: str(path).replace("\\", "/"))
    def test_wsl_metadata_reuses_precomputed_project_roots(self, translate, _imports):
        roots = web.wsl_module_roots("DEMO", "Ubuntu")
        calls = translate.call_count

        for name in ("sale", "stock", "mrp"):
            web.wsl_module_metadata("DEMO", f"{roots[0]}/{name}", f"{roots[1]}/{name}", True, "Ubuntu", roots=roots)

        self.assertEqual(calls, translate.call_count)


class ContainerStatusBatchTests(unittest.TestCase):
    def setUp(self):
        # Scénarios de repli CLI : l'API du moteur ne doit pas viser le Docker du poste.
        patcher = patch("odoo_manager_web.active_engine_client", return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)

    @patch("odoo_manager_web.run_capture")
    def test_skips_docker_probe_when_there_are_no_projects(self, run_capture):
        self.assertEqual(web.container_statuses(()), {})
        run_capture.assert_not_called()

    @patch("odoo_manager_web.run_capture")
    def test_reads_all_container_states_with_one_docker_call(self, run_capture):
        run_capture.return_value = (0, "odoo-DEMO|running\npostgresql-DEMO|exited\n")

        statuses = web.container_statuses(("odoo-DEMO", "postgresql-DEMO", "odoo-MISSING"))

        self.assertEqual(
            statuses,
            {"odoo-DEMO": "running", "postgresql-DEMO": "exited", "odoo-MISSING": "absent"},
        )
        self.assertEqual(run_capture.call_count, 1)


class ContainerStatusEngineApiTests(unittest.TestCase):
    """La boucle d'événements relit ces états toutes les 2 s : 8 ms par l'API contre 150 ms par la CLI."""

    @patch("odoo_manager_web.run_capture")
    @patch("odoo_manager_web.active_engine_client")
    def test_states_come_from_the_engine_api(self, engine_client, run_capture):
        engine_client.return_value = Mock(container_states=Mock(return_value={"odoo-DEMO": "running"}))

        statuses = web.container_statuses(("odoo-DEMO", "postgresql-DEMO"))

        self.assertEqual({"odoo-DEMO": "running", "postgresql-DEMO": "absent"}, statuses)
        run_capture.assert_not_called()

    @patch("odoo_manager_web.run_capture")
    @patch("odoo_manager_web.active_engine_client")
    def test_unreachable_api_falls_back_to_the_cli(self, engine_client, run_capture):
        engine_client.return_value = Mock(container_states=Mock(side_effect=web.EngineUnavailable("pipe absent")))
        run_capture.return_value = (0, "odoo-DEMO|running\n")

        self.assertEqual({"odoo-DEMO": "running"}, web.container_statuses(("odoo-DEMO",)))
        self.assertEqual(1, run_capture.call_count)


class PortBusyTests(unittest.TestCase):
    """Sous WSL, le Traefik de Docker Desktop tient le port 80 dans le réseau partagé de la VM."""

    def table(self, lines):
        handle = tempfile.NamedTemporaryFile("w", delete=False, suffix=".tcp", encoding="ascii")
        handle.write("  sl  local_address rem_address   st\n")
        handle.write("".join(lines))
        handle.close()
        self.addCleanup(os.unlink, handle.name)
        return handle.name

    def test_a_listening_socket_on_port_80_is_detected(self):
        # 0100007F:0050 = 127.0.0.1:80, état 0A = LISTEN (relevé réel sous WSL avec Docker Desktop).
        table = self.table(["   0: 0100007F:0050 00000000:0000 0A 00000000:00000000 00:00000000 00000000\n"])
        self.assertTrue(web.local_port_listening(80, tables=(table,)))

    def test_an_established_connection_is_not_a_listener(self):
        table = self.table(["   0: 0100007F:0050 0100007F:D431 01 00000000:00000000 00:00000000 00000000\n"])
        self.assertFalse(web.local_port_listening(80, tables=(table,)))

    def test_another_port_does_not_count(self):
        table = self.table(["   0: 00000000:1F90 00000000:0000 0A 00000000:00000000 00:00000000 00000000\n"])
        self.assertFalse(web.local_port_listening(80, tables=(table,)))

    def test_missing_tables_mean_no_conflict(self):
        self.assertFalse(web.local_port_listening(80, tables=("/nonexistent/tcp",)))


class AllowedOriginsTests(unittest.TestCase):
    """Interface ouverte dans un navigateur par une autre adresse, réglée dans Paramètres › Avancé."""

    def headers(self, origin):
        return {"Host": "127.0.0.1:18765", "Origin": origin}

    def test_an_origin_set_in_the_settings_is_accepted_and_others_still_refused(self):
        settings = ManagerSettings.from_dict({"allowed_origins": ["http://rika.localhost"]}, "/tmp/workspace")
        with patch.object(web, "SETTINGS", settings):
            self.assertEqual("", web.untrusted_request_reason(self.headers("http://rika.localhost")))
            self.assertEqual(
                "Origine non autorisée.", web.untrusted_request_reason(self.headers("http://dev.demo.localhost"))
            )
            handler = Mock()
            handler.headers = {"Origin": "http://rika.localhost"}
            web.add_cors_headers(handler)
            handler.send_header.assert_any_call("Access-Control-Allow-Origin", "http://rika.localhost")
            self.assertIn("http://rika.localhost", web.settings_snapshot()["active_browser_origins"])

    def test_the_packaged_app_ignores_origins_set_in_the_settings(self):
        settings = ManagerSettings.from_dict({"allowed_origins": ["http://rika.localhost"]}, "/tmp/workspace")
        with patch.object(web, "SETTINGS", settings), patch.object(web.sys, "frozen", True, create=True):
            self.assertTrue(web.untrusted_request_reason(self.headers("http://rika.localhost")))

    def project_service(self, workspace):
        return web.ProjectService(ManagerSettings.from_dict({}, str(workspace)), workspace)

    def test_a_malformed_origin_is_reported_instead_of_dropped(self):
        with tempfile.TemporaryDirectory() as temporary:
            with patch.object(web, "project_service", return_value=self.project_service(Path(temporary))):
                self.assertEqual(
                    web.validated_allowed_origins(["HTTP://Rika.localhost/", "http://rika.localhost"]),
                    ["http://rika.localhost"],
                )
                with self.assertRaisesRegex(ValueError, "Adresse non reconnue"):
                    web.validated_allowed_origins(["http://rika.localhost", "http://*.localhost"])
                with self.assertRaisesRegex(ValueError, "illisible"):
                    web.validated_allowed_origins("http://rika.localhost")

    def test_the_address_of_an_odoo_project_is_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            (workspace / "RODIS_SDKLM20").mkdir()
            (workspace / "RODIS_SDKLM20" / "docker-compose.yml").write_text(
                "services:\n  odoo:\n    labels:\n"
                '      - "traefik.http.routers.rodis.rule=Host(`erp.rodis.localhost`)"\n',
                encoding="utf-8",
            )
            with patch.object(web, "project_service", return_value=self.project_service(workspace)):
                for origin in ("http://dev.rodis_sdklm20.localhost", "http://erp.rodis.localhost:8080"):
                    with self.subTest(origin=origin), self.assertRaisesRegex(ValueError, "projet Odoo RODIS_SDKLM20"):
                        web.validated_allowed_origins([origin])
                self.assertEqual(web.validated_allowed_origins(["http://rika.localhost"]), ["http://rika.localhost"])


class MigrationSourceTests(unittest.TestCase):
    """L'application transmet l'ancien dossier Windows au backend lancé dans la distribution."""

    def test_source_comes_from_the_application_when_not_configured(self):
        settings = ManagerSettings.from_dict({}, "/tmp/workspace")
        with (
            patch.object(web, "SETTINGS", settings),
            patch.dict(web.os.environ, {"ODOO_MANAGER_LEGACY_WORKSPACE": "/mnt/c/Users/a/Odoo-projects"}),
        ):
            self.assertEqual(Path("/mnt/c/Users/a/Odoo-projects"), web.legacy_workspace_path())

    def test_an_explicit_setting_wins(self):
        settings = ManagerSettings.from_dict({"legacy_workspace": "/mnt/d/Projets"}, "/tmp/workspace")
        with (
            patch.object(web, "SETTINGS", settings),
            patch.dict(web.os.environ, {"ODOO_MANAGER_LEGACY_WORKSPACE": "/mnt/c/Users/a/Odoo-projects"}),
        ):
            self.assertEqual(Path("/mnt/d/Projets"), web.legacy_workspace_path())

    def test_no_source_means_no_migration_offer(self):
        settings = ManagerSettings.from_dict({}, "/tmp/workspace")
        with patch.object(web, "SETTINGS", settings), patch.dict(web.os.environ, {}, clear=True):
            self.assertIsNone(web.legacy_workspace_path())
            self.assertFalse(web.migration_snapshot()["available"])


class ProjectDiscoveryTests(unittest.TestCase):
    def test_project_dirs_ignores_inaccessible_compose_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            project = workspace / "DEMO"
            project.mkdir()
            (project / "compose.yml").write_text("services: {}\n", encoding="utf-8")
            inaccessible = workspace / "restricted"
            inaccessible.mkdir()
            protected_compose = inaccessible / "docker-compose.yml"
            original_exists = Path.exists

            def exists(path):
                if path == protected_compose:
                    raise PermissionError(5, "Access is denied", str(path))
                return original_exists(path)

            previous_workspace = web.WORKSPACE
            try:
                web.WORKSPACE = workspace
                with patch.object(Path, "exists", autospec=True, side_effect=exists):
                    projects = web.project_dirs()
            finally:
                web.WORKSPACE = previous_workspace

        self.assertEqual(projects, ["DEMO"])

    @patch("odoo_manager_web.run_capture", return_value=(1, "unavailable"))
    @patch("odoo_manager_web.project_dirs", return_value=["DEMO"])
    def test_overview_survives_workspace_becoming_inaccessible(
        self,
        _project_dirs,
        _run_capture,
    ):
        workspace = Path(r"\\wsl.localhost\Ubuntu\home\gbr\Odoo-projects")

        def exists(path):
            if str(path).startswith(str(workspace)):
                raise OSError(1, "Incorrect function", str(path))
            return False

        previous_workspace = web.WORKSPACE
        try:
            web.WORKSPACE = workspace
            with patch.object(Path, "exists", autospec=True, side_effect=exists):
                payload = web.overview(
                    {
                        "running": False,
                        "message": "Docker indisponible.",
                    }
                )
        finally:
            web.WORKSPACE = previous_workspace

        self.assertEqual(len(payload["projects"]), 1)
        self.assertEqual(payload["projects"][0]["name"], "DEMO")
        self.assertEqual(payload["projects"][0]["url"], "http://dev.DEMO.localhost/")


class CommandWorkingDirectoryTests(unittest.TestCase):
    @patch("odoo_manager_web.subprocess.run")
    def test_missing_default_workspace_uses_existing_parent(self, run):
        run.return_value = Mock(returncode=0, stdout="ok")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            previous_workspace = web.WORKSPACE
            try:
                web.WORKSPACE = root / "not-created-yet"
                code, output = web.run_capture(["docker", "ps"])
            finally:
                web.WORKSPACE = previous_workspace

        self.assertEqual((code, output), (0, "ok"))
        self.assertEqual(Path(run.call_args.kwargs["cwd"]), root)

    @patch("odoo_manager_web.subprocess.run")
    def test_inaccessible_wsl_workspace_uses_safe_host_directory(self, run):
        run.return_value = Mock(returncode=0, stdout="ok")
        inaccessible = Path(r"\\wsl.localhost\Ubuntu\home\gbr\Odoo-projects")
        original_is_dir = Path.is_dir

        def is_dir(path):
            if path in (inaccessible, inaccessible.parent):
                raise OSError(1, "Incorrect function", str(path))
            return original_is_dir(path)

        previous_workspace = web.WORKSPACE
        try:
            web.WORKSPACE = inaccessible
            with patch.object(Path, "is_dir", autospec=True, side_effect=is_dir):
                code, output = web.run_capture(["docker", "ps"])
        finally:
            web.WORKSPACE = previous_workspace

        self.assertEqual((code, output), (0, "ok"))
        self.assertEqual(Path(run.call_args.kwargs["cwd"]), Path.home())

    @patch("odoo_manager_web.subprocess.run")
    def test_missing_explicit_working_directory_is_reported_without_execution(self, run):
        with tempfile.TemporaryDirectory() as temporary:
            missing = Path(temporary) / "missing-project"
            code, output = web.run_capture(["docker", "compose", "ps"], cwd=missing)

        self.assertEqual(code, 2)
        self.assertIn("Dossier de travail introuvable", output)
        run.assert_not_called()

    @patch("odoo_manager_web.platform_id", return_value="windows")
    @patch("odoo_manager_web.wsl_command_with_cwd")
    @patch("odoo_manager_web.subprocess.run")
    def test_wsl_command_translates_windows_cwd_before_execution(self, run, prepare_cwd, _platform):
        windows_cwd = Path(r"C:\Users\Demo\Odoo-projects\DEMO")
        prepared = ["wsl.exe", "--cd", "/mnt/c/Users/Demo/Odoo-projects/DEMO", "--exec", "docker", "compose", "ps"]
        prepare_cwd.return_value = prepared
        run.return_value = Mock(returncode=0, stdout="ok")

        code, output = web.run_capture(
            ["wsl.exe", "--exec", "docker", "compose", "ps"],
            cwd=windows_cwd,
        )

        self.assertEqual((code, output), (0, "ok"))
        prepare_cwd.assert_called_once()
        self.assertEqual(run.call_args.args[0], prepared)
        self.assertEqual(Path(run.call_args.kwargs["cwd"]), Path.home())


class PostgresServerWarningTests(unittest.TestCase):
    # Écrit par PostgreSQL à chaque connexion quand son image trie le texte autrement (cas réel).
    COLLATION_WARNING = (
        'WARNING:  database "postgres" has a collation version mismatch\n'
        "DETAIL:  The database was created using collation version 2.41, "
        "but the operating system provides version 2.36.\n"
        "HINT:  Rebuild all objects in this database that use the default collation and run "
        "ALTER DATABASE postgres REFRESH COLLATION VERSION, or build PostgreSQL with the right library version.\n"
    )

    @patch("odoo_manager_web.container_status", return_value="running")
    @patch("odoo_manager_web.subprocess.run")
    def test_database_list_never_shows_server_warnings_as_databases(self, run, _status):
        run.return_value = Mock(returncode=0, stdout="akaaz_05102026\npostgres\n", stderr=self.COLLATION_WARNING)

        self.assertEqual(["akaaz_05102026", "postgres"], web.list_databases_for("AKAAZ"))
        self.assertEqual(subprocess.PIPE, run.call_args.kwargs["stderr"])

    @patch("odoo_manager_web.subprocess.run")
    def test_failed_query_still_reports_the_server_error(self, run):
        run.return_value = Mock(returncode=2, stdout="", stderr='psql: error: database "gone" does not exist')

        with self.assertRaisesRegex(RuntimeError, '"gone" does not exist'):
            web.db_query_lines("AKAAZ", "gone", "select 1;")


class WslManagerCommandTests(unittest.TestCase):
    def test_generic_command_environment_keeps_host_paths(self):
        previous_settings = web.SETTINGS
        previous_workspace = web.WORKSPACE
        try:
            web.SETTINGS = ManagerSettings.from_dict(
                {
                    "execution_mode": "wsl",
                    "wsl_distribution": "Ubuntu",
                    "traefik_directory": r"C:\Users\Demo\docker-local-tools\traefik",
                },
                r"C:\Users\Demo\Odoo-projects",
            )
            web.WORKSPACE = Path(r"C:\Users\Demo\Odoo-projects")

            environment = web.command_env()
        finally:
            web.SETTINGS = previous_settings
            web.WORKSPACE = previous_workspace

        self.assertEqual(environment["ODOO_WORKSPACE"], r"C:\Users\Demo\Odoo-projects")
        self.assertEqual(
            environment["TRAEFIK_DIR"],
            r"C:\Users\Demo\docker-local-tools\traefik",
        )


class BootstrapSnapshotTests(unittest.TestCase):
    @patch("odoo_manager_core.job_queue.jobs_snapshot", return_value=[])
    @patch("odoo_manager_web.container_status", return_value="absent")
    @patch("odoo_manager_web.docker_status")
    def test_first_start_succeeds_before_default_workspace_exists(
        self,
        docker_status,
        _container_status,
        _jobs_snapshot,
    ):
        docker_status.return_value = {
            "state": "ready",
            "installed": True,
            "running": True,
            "message": "Docker est opérationnel.",
            "platform": "windows",
            "execution_mode": "native",
            "can_start": False,
        }
        with tempfile.TemporaryDirectory() as temporary:
            previous_workspace = web.WORKSPACE
            try:
                web.WORKSPACE = Path(temporary) / "Odoo-projects"
                payload = web.bootstrap_snapshot()
            finally:
                web.WORKSPACE = previous_workspace

        self.assertEqual(payload["overview"]["projects"], [])
        self.assertFalse(payload["system_status"]["workspace_exists"])
        self.assertFalse(payload["settings"]["workspace_exists"])

    @patch("odoo_manager_core.job_queue.jobs_snapshot", return_value=[])
    @patch("odoo_manager_web.container_status", return_value="absent")
    @patch("odoo_manager_web.docker_status")
    def test_inaccessible_wsl_workspace_does_not_block_startup(
        self,
        docker_status,
        _container_status,
        _jobs_snapshot,
    ):
        docker_status.return_value = {
            "state": "ready",
            "installed": True,
            "running": True,
            "message": "Docker est opérationnel.",
            "platform": "windows",
            "execution_mode": "wsl",
            "can_start": False,
        }
        inaccessible = Path(r"\\wsl.localhost\Ubuntu\home\gbr\Odoo-projects")
        original_is_dir = Path.is_dir

        def is_dir(path):
            if path == inaccessible:
                raise OSError(1, "Incorrect function", str(path))
            return original_is_dir(path)

        previous_workspace = web.WORKSPACE
        try:
            web.WORKSPACE = inaccessible
            with patch.object(Path, "is_dir", autospec=True, side_effect=is_dir):
                payload = web.bootstrap_snapshot()
        finally:
            web.WORKSPACE = previous_workspace

        self.assertEqual(payload["overview"]["projects"], [])
        self.assertFalse(payload["system_status"]["workspace_exists"])
        self.assertFalse(payload["settings"]["workspace_exists"])

    @patch("odoo_manager_core.job_queue.jobs_snapshot", return_value=[])
    @patch("odoo_manager_web.project_dirs", return_value=[])
    @patch("odoo_manager_web.traefik_status")
    @patch("odoo_manager_web.docker_status")
    def test_bootstrap_uses_one_coherent_docker_probe(
        self,
        docker_status,
        traefik_status,
        _project_dirs,
        _jobs_snapshot,
    ):
        docker = {
            "state": "ready",
            "installed": True,
            "running": True,
            "message": "Docker est opérationnel.",
            "platform": "macos",
            "execution_mode": "native",
            "can_start": False,
        }
        docker_status.return_value = docker
        traefik_status.return_value = {"state": "running", "running": True}

        payload = web.bootstrap_snapshot()

        docker_status.assert_called_once_with(web.SETTINGS)
        traefik_status.assert_called_once_with(docker)
        self.assertIs(payload["system_status"]["docker"], docker)
        self.assertTrue(payload["overview"]["docker_ok"])
        self.assertEqual(payload["overview"]["docker_message"], docker["message"])
        self.assertEqual(payload["settings"]["platform"], web.platform_id())

    @patch("odoo_manager_web.docker_status")
    def test_settings_snapshot_does_not_probe_docker(self, docker_status):
        payload = web.settings_snapshot()

        docker_status.assert_not_called()
        self.assertIn(payload["platform"], {"macos", "windows", "linux"})


class TraefikPathTests(unittest.TestCase):
    @patch("odoo_manager_web.Path.home")
    def test_wsl_mode_uses_concrete_host_traefik_path(self, home):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            home.return_value = root
            previous_settings = web.SETTINGS
            try:
                web.SETTINGS = ManagerSettings.from_dict(
                    {"execution_mode": "wsl", "wsl_distribution": "Ubuntu"},
                    root / "Odoo-projects",
                )
                expected = root / "docker-local-tools" / "traefik"
                self.assertEqual(web.local_traefik_directory(), expected)
                self.assertEqual(web.traefik_directory_label(), str(expected))
            finally:
                web.SETTINGS = previous_settings


class TraefikDetectionStatusTests(unittest.TestCase):
    class DockerRunner:
        def __init__(self, containers):
            self.containers = containers

        def capture(self, command, cwd=None, timeout=10):
            if command[1:5] == ["ps", "-a", "--no-trunc", "--format"]:
                return 0, "\n".join(self.containers)
            if command[1:3] == ["inspect", "-f"]:
                return 0, '["--entrypoints.web.address=:80"]\t[]'
            return 1, ""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.traefik = self.root / "docker-local-tools" / "traefik"
        self.traefik.mkdir(parents=True)
        (self.traefik / "docker-compose.yml").write_text(
            'services:\n  traefik:\n    container_name: traefik\n    ports:\n      - "8090:80"\n', encoding="utf-8"
        )
        self.project = self.root / "DEMO"
        self.project.mkdir()
        (self.project / "docker-compose.yml").write_text(
            "labels:\n  - rule=Host(`dev.DEMO.localhost`)\n", encoding="utf-8"
        )
        web.invalidate_traefik_detection()
        reset_traefik_entrypoint_cache()

    def tearDown(self):
        web.invalidate_traefik_detection()
        self.temporary.cleanup()

    def status_with(self, containers, docker_running=True):
        runner = self.DockerRunner(containers)
        service = web.ProjectService(web.SETTINGS, self.root, traefik_dir=self.traefik, runner=runner)
        with (
            patch("odoo_manager_web.project_service", return_value=service),
            patch("odoo_manager_web.local_traefik_directory", return_value=self.traefik),
            patch("odoo_manager_web.compose_file", return_value=self.project / "docker-compose.yml"),
        ):
            web.invalidate_traefik_detection()
            return web.traefik_status({"running": docker_running}), web.project_url("DEMO")

    @staticmethod
    def container(name, ports, networks="traefik-local", working_dir=""):
        return "\t".join(("id-" + name, name, "traefik:3.6", "running", ports, networks, working_dir, ""))

    def test_existing_traefik_is_reported_as_running_with_its_port(self):
        status, url = self.status_with([self.container("edge", "0.0.0.0:8000->80/tcp", working_dir="/opt/edge")])

        self.assertTrue(status["running"])
        self.assertTrue(status["external"])
        self.assertEqual(8000, status["http_port"])
        self.assertIn("(edge)", status["message"])
        self.assertIn("(port HTTP 8000)", status["message"])
        self.assertEqual("http://dev.DEMO.localhost:8000/", url)

    def test_incompatible_existing_traefik_is_a_conflict_not_a_ready_proxy(self):
        status, _url = self.status_with([self.container("edge", "0.0.0.0:80->80/tcp", networks="proxy")])

        self.assertFalse(status["running"])
        self.assertEqual("conflict", status["state"])
        self.assertIn("réseau traefik-local", status["message"])

    def test_configured_port_is_used_while_docker_is_stopped(self):
        status, _url = self.status_with([], docker_running=False)

        self.assertEqual(8090, status["http_port"])
        self.assertEqual("stopped", status["state"])


class JobQueueAndCancellationTests(unittest.TestCase):
    def setUp(self):
        with job_queue.JOBS_LOCK:
            self.previous_jobs = job_queue.JOBS.copy()
            self.previous_next_job_id = job_queue.NEXT_JOB_ID
            job_queue.JOBS.clear()
            job_queue.NEXT_JOB_ID = 1
        self.releases = []

    def tearDown(self):
        for release in self.releases:
            release.set()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            with job_queue.JOBS_LOCK:
                if not any(job.status in job_queue.JOB_UNFINISHED_STATUSES for job in job_queue.JOBS.values()):
                    break
            time.sleep(0.01)
        with job_queue.JOBS_LOCK:
            job_queue.JOBS.clear()
            job_queue.JOBS.update(self.previous_jobs)
            job_queue.NEXT_JOB_ID = self.previous_next_job_id

    def wait_until(self, predicate, timeout=5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.01)
        self.fail("condition non atteinte")

    def blocking_target(self, started=None, fail=False):
        release = threading.Event()
        self.releases.append(release)

        def target(job):
            if started is not None:
                started.append(job.id)
            while not release.wait(0.02):
                pass
            if fail:
                raise RuntimeError("échec volontaire")

        return release, target

    def test_second_action_on_a_project_waits_then_starts(self):
        release, start_target = self.blocking_target()
        ran = []
        start = job_queue.Job("Démarrer DEMO", start_target, project="DEMO")
        update = job_queue.Job("Mettre à jour sale", lambda job: ran.append(job.id), project="DEMO")
        other_project = job_queue.Job("Démarrer AUTRE", lambda job: ran.append(job.id), project="AUTRE")

        self.assertEqual("running", start.status)
        self.assertEqual("queued", update.status)
        self.wait_until(lambda: other_project.status == "done")
        with job_queue.JOBS_LOCK:
            self.assertEqual("Après « Démarrer DEMO »", job_queue.job_cancel_payload(update)["waiting_for"])

        release.set()
        self.wait_until(lambda: update.status == "done")
        self.assertEqual([other_project.id, update.id], ran)

    def test_queued_actions_are_cancelled_when_the_previous_one_fails(self):
        release, failing = self.blocking_target(fail=True)
        ran = []
        first = job_queue.Job("Démarrer DEMO", failing, project="DEMO")
        queued = job_queue.Job("Mettre à jour sale", lambda job: ran.append(job.id), project="DEMO")

        release.set()
        self.wait_until(lambda: queued.status == "cancelled")

        self.assertEqual("error", first.status)
        self.assertEqual([], ran)
        self.assertIn("« Démarrer DEMO » a échoué", queued.error_message)

    def test_action_on_all_projects_waits_for_project_actions(self):
        release, target = self.blocking_target()
        job_queue.Job("Démarrer DEMO", target, project="DEMO")
        update_all = job_queue.Job("MAJ tous les projets", lambda job: None, resources={"*"})
        unrelated = job_queue.Job("Installer Git pour Windows", lambda job: None, resources={"git"})

        self.assertEqual("queued", update_all.status)
        self.wait_until(lambda: unrelated.status == "done")
        release.set()
        self.wait_until(lambda: update_all.status == "done")

    def test_queued_action_can_be_removed_without_running(self):
        release, target = self.blocking_target()
        job_queue.Job("Démarrer DEMO", target, project="DEMO")
        ran = []
        queued = job_queue.Job("Mettre à jour sale", lambda job: ran.append(job.id), project="DEMO")

        job_queue.cancel_job(queued.id)
        release.set()
        time.sleep(0.1)

        self.assertEqual("cancelled", queued.status)
        self.assertEqual([], ran)
        self.assertIn("Retirée de la file d'attente", queued.error_message)

    def test_running_action_stops_and_rolls_back_newest_change_first(self):
        steps = []

        def target(job):
            web.job_control.on_cancel("retrait de la base", lambda: steps.append("base"))
            web.job_control.on_cancel("arrêt des conteneurs", lambda: steps.append("conteneurs"))
            job.add("Démarrage...")
            while True:
                job.add("Attente Odoo...")
                web.job_control.sleep(0.05)

        job = job_queue.Job("Restaurer demo", target, project="DEMO")
        self.wait_until(lambda: any("Attente Odoo" in line for line in job.lines))

        job_queue.cancel_job(job.id)
        self.wait_until(lambda: job.status == "cancelled")

        self.assertEqual(["conteneurs", "base"], steps)
        self.assertEqual("Action arrêtée par l'utilisateur.", job.error_message)
        self.assertTrue(any(line.startswith("Retour arrière : arrêt des conteneurs") for line in job.lines))

    def test_cancelled_running_action_cancels_queued_followers(self):
        def target(job):
            while True:
                web.job_control.sleep(0.05)

        running = job_queue.Job("Démarrer DEMO", target, project="DEMO")
        queued = job_queue.Job("Mettre à jour sale", lambda job: None, project="DEMO")

        job_queue.cancel_job(running.id)
        self.wait_until(lambda: queued.status == "cancelled")

        self.assertIn("a été arrêtée", queued.error_message)

    def test_non_interruptible_and_irreversible_steps_refuse_cancellation(self):
        release, target = self.blocking_target()
        target.__name__ = "install_git_job"
        installer = job_queue.Job("Installer Git pour Windows", target, resources={"git"})
        with self.assertRaisesRegex(ValueError, "ne peut pas être arrêtée : l'installeur Windows"):
            job_queue.cancel_job(installer.id)
        release.set()

        in_step = threading.Event()
        leave_step = threading.Event()
        self.releases.append(leave_step)

        def dropping(job):
            with web.job_control.protected("suppression de la base demo par Odoo", irreversible=True):
                in_step.set()
                leave_step.wait(5)

        drop = job_queue.Job("Supprimer base demo", dropping, project="DEMO")
        in_step.wait(5)
        with job_queue.JOBS_LOCK:
            self.assertFalse(job_queue.job_cancel_payload(drop)["cancellable"])
        with self.assertRaisesRegex(ValueError, "étape irréversible en cours"):
            job_queue.cancel_job(drop.id)
        leave_step.set()
        self.wait_until(lambda: drop.status == "done")

    def test_cancel_request_arriving_after_the_last_step_keeps_the_action_done(self):
        in_last_step = threading.Event()
        finish = threading.Event()
        self.releases.append(finish)

        def target(job):
            with web.job_control.protected("git pull du projet"):
                in_last_step.set()
                finish.wait(5)

        job = job_queue.Job("MAJ projet DEMO", target, project="DEMO")
        in_last_step.wait(5)
        job_queue.cancel_job(job.id)
        self.assertEqual("cancelling", job.status)
        finish.set()
        self.wait_until(lambda: job.status not in job_queue.JOB_UNFINISHED_STATUSES)

        # L'étape protégée se termine puis l'arrêt s'applique : aucun retour arrière n'était enregistré.
        self.assertEqual("cancelled", job.status)

    def test_finished_action_cannot_be_cancelled(self):
        job = job_queue.Job("Rapide", lambda current: None)
        self.wait_until(lambda: job.status == "done")
        with self.assertRaisesRegex(ValueError, "déjà terminée"):
            job_queue.cancel_job(job.id)


class ModuleFailureHintTests(unittest.TestCase):
    PARSE_ERROR = (
        "La commande Odoo a échoué avec le code 255. Dernière erreur Odoo : odoo.tools.convert.ParseError: "
        "while parsing /home/odoo/srv/server/addons/sudokeys_project_tracking/views/res_config_settings_views.xml:3 "
        "- Le champ `payslip_generate_and_send_trigger` n'existe pas"
    )

    @patch("odoo_manager_web.ignored_missing_modules", return_value={"old_excluded"})
    @patch("odoo_manager_web.module_dirs", return_value=[Path("/addons/base"), Path("/addons/project")])
    @patch(
        "odoo_manager_web.installed_modules",
        return_value={
            "base": {"state": "installed"},
            "project": {"state": "installed"},
            "hr_payroll": {"state": "installed"},
            "old_excluded": {"state": "installed"},
            "studio_customization": {"state": "installed"},
            "website": {"state": "uninstalled"},
        },
    )
    def test_missing_field_error_names_installed_modules_without_code(self, _states, _dirs, _ignored):
        hint = web.missing_code_failure_hint("sudokeys_v19", "sudokeys_17092016", self.PARSE_ERROR)

        self.assertIn("(hr_payroll)", hint)
        self.assertIn("sudokeys_17092016", hint)

    @patch("odoo_manager_web.installed_modules")
    def test_unrelated_errors_do_not_query_the_database(self, installed_modules):
        hint = web.missing_code_failure_hint("demo", "db", "SyntaxError: invalid syntax")

        self.assertEqual("", hint)
        installed_modules.assert_not_called()

    def test_missing_external_dependency_names_the_python_package(self):
        message = (
            "La commande Odoo a échoué avec le code 255. Dernière erreur Odoo : odoo.exceptions.UserError: "
            "Impossible d'installer le module \"sodial_stock\" à cause d'une dépendance externe non trouvée : svglib"
        )

        hint = web.external_dependency_failure_hint(message)

        self.assertIn("svglib", hint)
        self.assertIn("requirements_pip.txt", hint)

    def test_unrelated_errors_produce_no_external_dependency_hint(self):
        hint = web.external_dependency_failure_hint("SyntaxError: invalid syntax")

        self.assertEqual("", hint)

    def test_undeclared_dependency_is_read_from_the_raw_traceback(self):
        message = (
            "Traceback (most recent call last):\n"
            '  File "odoo/addons/sodial_stock/models/report.py", line 3, in <module>\n'
            "    import svglib\n"
            "ModuleNotFoundError: No module named 'svglib'"
        )

        self.assertEqual("svglib", web.missing_python_import(message))

    def test_odoo_18_external_dependency_names_the_package_not_the_word_external(self):
        message = (
            'odoo.exceptions.UserError: Impossible d\'installer le module "fs_storage" à cause d\'une dépendance '
            "externe non trouvée : External dependency fsspec>=2024.5.0 not installed: No package metadata was "
            "found for fsspec"
        )

        self.assertEqual("fsspec", web.missing_python_import(message))

    def test_version_mismatch_names_the_package_and_keeps_the_constraint(self):
        message = (
            'odoo.exceptions.UserError: Impossible d\'installer le module "mcp_server" à cause d\'une dépendance '
            "externe non trouvée : External dependency version mismatch: authlib>=1.6.12,<1.7.0 (installed: 1.9.11)"
        )

        self.assertEqual("authlib", web.missing_python_import(message))
        self.assertEqual("authlib>=1.6.12,<1.7.0", web.python_version_requirement(message))
        hint = web.external_dependency_failure_hint(message)
        self.assertIn("authlib>=1.6.12,<1.7.0", hint)
        self.assertIn("1.9.11", hint)
        self.assertNotIn("« version »", hint)

    def test_installed_package_that_fails_to_load_is_read_from_the_traceback(self):
        message = (
            '  File "/home/_venv/lib/python3.8/site-packages/werkzeug/serving.py", line 306, in run_wsgi\n'
            "    execute(self.server.app)\n"
            '  File "/home/odoo/srv/server/addons/securidom_crm/models/crm_lead.py", line 3, in <module>\n'
            "    from pyairtable import Api\n"
            '  File "/home/_venv/lib/python3.8/site-packages/pyairtable/api/api.py", line 3, in <module>\n'
            "    from typing import Any, TypeAlias, TypeVar\n"
            "ImportError: cannot import name 'TypeAlias' from 'typing' (/usr/local/lib/python3.8/typing.py)"
        )

        self.assertEqual("pyairtable", web.missing_python_import(message))

    def test_partially_initialized_import_locates_the_file_in_the_module(self):
        imported = command_output.partially_initialized_import(
            "Dernière erreur Odoo : ImportError: cannot import name 'stock_landed_cost' from partially initialized "
            "module 'odoo.addons.akaaz_base.models' (most likely due to a circular import) "
            "(/home/odoo/srv/server/addons/akaaz_base/models/__init__.py)"
        )

        self.assertEqual(
            {
                "module": "akaaz_base",
                "name": "stock_landed_cost",
                "file": "models/stock_landed_cost.py",
                "init": "models/__init__.py",
                "directory": "/home/odoo/srv/server/addons/akaaz_base/models",
            },
            imported,
        )

    def test_partially_initialized_import_at_the_module_root(self):
        imported = command_output.partially_initialized_import(
            "ImportError: cannot import name 'wizard' from partially initialized module 'odoo.addons.sale_x' "
            "(most likely due to a circular import) (/mnt/extra-addons/sale_x/__init__.py)"
        )

        self.assertEqual(("wizard.py", "__init__.py"), (imported["file"], imported["init"]))
        self.assertEqual("/mnt/extra-addons/sale_x", imported["directory"])

    def test_partially_initialized_import_ignores_python_packages_outside_odoo(self):
        self.assertIsNone(
            command_output.partially_initialized_import(
                "ImportError: cannot import name 'x' from partially initialized module 'requests' "
                "(most likely due to a circular import) (/usr/lib/python3/requests/__init__.py)"
            )
        )
        self.assertIsNone(command_output.partially_initialized_import("SyntaxError: invalid syntax"))

    def test_import_name_is_mapped_to_its_pypi_package_name(self):
        self.assertEqual("Pillow", web.python_package_for_import("PIL"))
        self.assertEqual("svglib", web.python_package_for_import("svglib"))

    def test_unrelated_errors_yield_no_python_import(self):
        self.assertEqual("", web.missing_python_import("SyntaxError: invalid syntax"))
        # Code d'un module Odoo absent : rien à installer avec pip.
        self.assertEqual("", web.missing_python_import("ModuleNotFoundError: No module named 'odoo.addons.sale_x'"))
        self.assertEqual("PyJWT", web.python_package_for_import("jwt"))

    def test_google_namespace_import_is_read_from_the_import_line(self):
        message = (
            "Traceback (most recent call last):\n"
            '  File "/mnt/extra-addons/gpx_drive/models/drive.py", line 4, in <module>\n'
            "    from google.oauth2 import service_account\n"
            "ModuleNotFoundError: No module named 'google'"
        )

        self.assertEqual("google-auth", web.python_package_for_import(web.missing_python_import(message)))
        genai = (
            '  File "/home/odoo/srv/server/addons/dev_scripter/models/gemini_ups.py", line 11, in <module>\n'
            "    from google import genai\n"
            "ModuleNotFoundError: No module named 'google'"
        )
        self.assertEqual("google-genai", web.python_package_for_import(web.missing_python_import(genai)))
        self.assertEqual("google-auth", web.python_package_for_import("google.oauth2"))
        self.assertEqual("google-cloud-storage", web.python_package_for_import("google.cloud.storage"))
        self.assertEqual(
            "google-cloud-storage",
            web.python_package_for_import(
                web.missing_python_import("ModuleNotFoundError: No module named 'google.cloud.storage'")
            ),
        )
        self.assertEqual("google-api-python-client", web.python_package_for_import("googleapiclient"))


class AutomaticPythonDependencyTests(unittest.TestCase):
    class LogJob:
        def __init__(self):
            self.lines = []

        def add(self, line):
            self.lines.append(line)

    @patch("odoo_manager_web.normalize_module_layout_for_action")
    @patch("odoo_manager_web.project_dirs", return_value=["demo"])
    @patch("odoo_manager_web.project_service")
    def test_missing_dependency_is_recorded_and_the_install_is_retried(self, project_service, _dirs, _normalize):
        service = project_service.return_value
        service.run_odoo_module_command.side_effect = [
            RuntimeError(
                "La commande Odoo a échoué avec le code 255. Dernière erreur Odoo : "
                "ModuleNotFoundError: No module named 'svglib'"
            ),
            None,
        ]
        job = self.LogJob()

        web.module_command_job(job, "--install-module", "demo", "db1", "sodial_stock")

        self.assertEqual(2, service.run_odoo_module_command.call_count)
        service.record_python_requirement.assert_called_once_with("demo", "svglib", log=job.add)
        self.assertTrue(any("svglib" in line for line in job.lines))

    @patch("odoo_manager_web.normalize_module_layout_for_action")
    @patch("odoo_manager_web.project_dirs", return_value=["demo"])
    @patch("odoo_manager_web.project_service")
    def test_repeated_failure_stops_retrying_and_raises_with_a_hint(self, project_service, _dirs, _normalize):
        service = project_service.return_value
        service.run_odoo_module_command.side_effect = RuntimeError(
            "Dernière erreur Odoo : ModuleNotFoundError: No module named 'svglib'"
        )
        job = self.LogJob()

        with self.assertRaisesRegex(RuntimeError, "svglib"):
            web.module_command_job(job, "--install-module", "demo", "db1", "sodial_stock")

        # Un seul essai supplémentaire : le paquet est déjà dans attempted_packages dès le 2e échec.
        self.assertEqual(2, service.run_odoo_module_command.call_count)
        service.record_python_requirement.assert_called_once_with("demo", "svglib", log=job.add)

    @patch("odoo_manager_web.normalize_module_layout_for_action")
    @patch("odoo_manager_web.project_dirs", return_value=["demo"])
    @patch("odoo_manager_web.project_service")
    def test_missing_postgres_extension_is_created_and_the_install_is_retried(self, project_service, _dirs, _normalize):
        service = project_service.return_value
        service.run_odoo_module_command.side_effect = [
            RuntimeError(
                'psycopg2.errors.InsufficientPrivilege: permission denied to create extension "vector"\n'
                "HINT:  Must be superuser to create this extension."
            ),
            None,
        ]
        job = self.LogJob()

        web.module_command_job(job, "--install-module", "demo", "test_compare", "ai_app")

        self.assertEqual(2, service.run_odoo_module_command.call_count)
        service.create_postgres_extension.assert_called_once_with("demo", "test_compare", "vector", log=job.add)
        self.assertTrue(any("vector" in line for line in job.lines))

    @patch("odoo_manager_web.normalize_module_layout_for_action")
    @patch("odoo_manager_web.project_dirs", return_value=["demo"])
    @patch("odoo_manager_web.project_service")
    def test_restored_database_missing_its_vector_type_gets_the_extension(self, project_service, _dirs, _normalize):
        # Restauration via Odoo : psql saute CREATE EXTENSION vector et les tables du module ai,
        # la mise à jour bute ensuite sur le type en les recréant.
        service = project_service.return_value
        service.run_odoo_module_command.side_effect = [
            RuntimeError('psycopg2.errors.UndefinedObject: type "vector" does not exist'),
            None,
        ]
        job = self.LogJob()

        web.module_command_job(job, "--update-module", "demo", "domotec_old", "ai")

        self.assertEqual(2, service.run_odoo_module_command.call_count)
        service.create_postgres_extension.assert_called_once_with("demo", "domotec_old", "vector", log=job.add)

    @patch("odoo_manager_web.missing_code_failure_hint")
    @patch("odoo_manager_web.normalize_module_layout_for_action")
    @patch("odoo_manager_web.project_dirs", return_value=["demo"])
    @patch("odoo_manager_web.project_service")
    def test_persistent_vector_type_error_does_not_blame_modules_without_code(
        self, project_service, _dirs, _normalize, missing_code_failure_hint
    ):
        service = project_service.return_value
        service.run_odoo_module_command.side_effect = RuntimeError(
            'psycopg2.errors.UndefinedObject: type "vector" does not exist'
        )

        with self.assertRaisesRegex(RuntimeError, "vector"):
            web.module_command_job(self.LogJob(), "--update-module", "demo", "domotec_old", "ai")

        missing_code_failure_hint.assert_not_called()

    def test_only_known_postgres_types_name_their_extension(self):
        self.assertEqual("vector", command_output.missing_postgres_extension('type "public.vector" does not exist'))
        self.assertEqual("vector", command_output.missing_postgres_extension('type "halfvec" does not exist'))
        self.assertEqual("", command_output.missing_postgres_extension('type "mood" does not exist'))

    REPORT_DUPLICATE_ERROR = (
        "La commande Odoo a échoué avec le code 255. Dernière erreur Odoo : odoo.tools.convert.ParseError: "
        "while parsing /home/odoo/srv/server/odoo/addons/l10n_fr/data/tax_report_data.xml:3, somewhere inside "
        "- cause d'origine : psycopg2.errors.UniqueViolation: duplicate key value violates unique constraint "
        '"account_report_expression_line_label_uniq"'
    )

    @patch("odoo_manager_web.normalize_module_layout_for_action")
    @patch("odoo_manager_web.project_dirs", return_value=["demo"])
    @patch("odoo_manager_web.project_service")
    def test_duplicate_report_expression_is_cleaned_and_the_update_is_retried(self, project_service, _dirs, _normalize):
        service = project_service.return_value
        service.run_odoo_module_command.side_effect = [RuntimeError(self.REPORT_DUPLICATE_ERROR), None]
        service.remove_orphan_report_expressions.return_value = 12
        job = self.LogJob()

        web.module_command_job(job, "--update-module", "demo", "db1", "all")

        self.assertEqual(2, service.run_odoo_module_command.call_count)
        service.remove_orphan_report_expressions.assert_called_once_with("demo", "db1", "l10n_fr", log=job.add)

    @patch("odoo_manager_web.normalize_module_layout_for_action")
    @patch("odoo_manager_web.project_dirs", return_value=["demo"])
    @patch("odoo_manager_web.project_service")
    def test_duplicate_report_expression_with_nothing_to_clean_is_not_retried(self, project_service, _dirs, _normalize):
        service = project_service.return_value
        service.run_odoo_module_command.side_effect = RuntimeError(self.REPORT_DUPLICATE_ERROR)
        service.remove_orphan_report_expressions.return_value = 0
        job = self.LogJob()

        with self.assertRaisesRegex(RuntimeError, "account_report_expression_line_label_uniq"):
            web.module_command_job(job, "--update-module", "demo", "db1", "all")

        self.assertEqual(1, service.run_odoo_module_command.call_count)


class TraefikInstallationTests(unittest.TestCase):
    class LogJob:
        def __init__(self):
            self.lines = []

        def add(self, line):
            self.lines.append(line)

    @patch("odoo_manager_web.project_service")
    @patch("odoo_manager_web.run_capture")
    @patch("odoo_manager_web.find_wsl_executable_distribution", return_value="Ubuntu-24.04")
    @patch("odoo_manager_web.host_executable_available", return_value=False)
    @patch("odoo_manager_web.platform_id", return_value="windows")
    @patch("odoo_manager_web.docker_status", return_value={"running": True})
    def test_windows_installs_traefik_with_git_available_only_in_wsl(
        self,
        _docker_status,
        _platform,
        _native_git,
        _wsl_git,
        run_capture,
        project_service,
    ):
        run_capture.return_value = (0, "git version 2.51.0")
        job = self.LogJob()

        web.install_traefik_job(job)

        git_command = run_capture.call_args.args[0]
        self.assertEqual(git_command, ["wsl.exe", "-d", "Ubuntu-24.04", "--exec", "git", "--version"])
        project_service.return_value.install_traefik.assert_called_once()
        self.assertIn("Git utilisé : WSL (Ubuntu-24.04).", job.lines)

    @patch("odoo_manager_web.project_service")
    @patch("odoo_manager_web.run_capture", return_value=(127, "introuvable"))
    @patch("odoo_manager_web.find_wsl_executable_distribution", return_value=None)
    @patch("odoo_manager_web.host_executable_available", return_value=False)
    @patch("odoo_manager_web.platform_id", return_value="windows")
    @patch("odoo_manager_web.docker_status", return_value={"running": True})
    def test_windows_reports_that_both_runtimes_were_checked(
        self,
        _docker_status,
        _platform,
        _native_git,
        _wsl_git,
        _run_capture,
        project_service,
    ):
        with self.assertRaisesRegex(RuntimeError, "côté Windows comme dans WSL"):
            web.install_traefik_job(self.LogJob())

        project_service.return_value.install_traefik.assert_not_called()


class MailpitTests(unittest.TestCase):
    class LogJob:
        def __init__(self):
            self.lines = []

        def add(self, line):
            self.lines.append(line)

    @patch("odoo_manager_web.run_stream", return_value=0)
    @patch("odoo_manager_web.container_status", return_value="absent")
    @patch("odoo_manager_web.run_capture", return_value=(0, "[]"))
    @patch("odoo_manager_web.docker_command", side_effect=lambda _settings, *args: ["docker", *args])
    @patch("odoo_manager_web.docker_status", return_value={"running": True})
    def test_first_start_runs_mailpit_on_the_traefik_network(
        self, _docker_status, _docker_command, _run_capture, _container_status, run_stream
    ):
        web.start_mailpit_job(self.LogJob())

        pull, tag, command = (call.args[1] for call in run_stream.call_args_list)
        # Téléchargée par son empreinte, nommée, puis lancée sous son nom.
        self.assertEqual(["docker", "pull", f"axllent/mailpit@{web.mailpit.MAILPIT_IMAGE_DIGEST}"], pull)
        self.assertEqual(
            ["docker", "tag", f"axllent/mailpit@{web.mailpit.MAILPIT_IMAGE_DIGEST}", web.mailpit.MAILPIT_IMAGE], tag
        )
        self.assertEqual(["docker", "run", "--detach", "--name", "mailpit"], command[:5])
        self.assertIn("traefik-local", command)
        self.assertIn("traefik.http.routers.mailpit.rule=Host(`mail.localhost`)", command)
        self.assertEqual(web.mailpit.MAILPIT_IMAGE, command[-1])

    @patch("odoo_manager_web.run_stream", return_value=1)
    @patch("odoo_manager_web.container_status", return_value="absent")
    @patch("odoo_manager_web.run_capture", return_value=(0, "[]"))
    @patch("odoo_manager_web.docker_command", side_effect=lambda _settings, *args: ["docker", *args])
    @patch("odoo_manager_web.docker_status", return_value={"running": True})
    def test_an_image_that_does_not_match_the_pinned_digest_is_never_started(
        self, _docker_status, _docker_command, _run_capture, _container_status, run_stream
    ):
        with self.assertRaisesRegex(RuntimeError, "télécharger Mailpit"):
            web.start_mailpit_job(self.LogJob())
        self.assertEqual(1, run_stream.call_count)
        self.assertEqual("pull", run_stream.call_args.args[1][1])

    @patch("odoo_manager_web.run_stream", return_value=0)
    @patch("odoo_manager_web.container_status", return_value="exited")
    @patch("odoo_manager_web.run_capture", return_value=(0, "[]"))
    @patch("odoo_manager_web.docker_command", side_effect=lambda _settings, *args: ["docker", *args])
    @patch("odoo_manager_web.docker_status", return_value={"running": True})
    def test_a_stopped_mailpit_is_restarted_instead_of_recreated(
        self, _docker_status, _docker_command, _run_capture, _container_status, run_stream
    ):
        web.start_mailpit_job(self.LogJob())

        self.assertEqual(["docker", "start", "mailpit"], run_stream.call_args.args[1])

    @patch("odoo_manager_web.run_stream")
    @patch("odoo_manager_web.run_capture", return_value=(1, "network traefik-local not found"))
    @patch("odoo_manager_web.docker_status", return_value={"running": True})
    def test_mailpit_needs_the_traefik_network(self, _docker_status, _run_capture, run_stream):
        with self.assertRaisesRegex(RuntimeError, "Traefik"):
            web.start_mailpit_job(self.LogJob())

        run_stream.assert_not_called()

    @patch("odoo_manager_web.container_status", return_value="running")
    def test_status_gives_the_mail_url_on_the_traefik_port(self, _container_status):
        status = web.mailpit_status({"running": True}, {"running": True, "http_port": 8080})

        self.assertTrue(status["running"])
        self.assertFalse(status["can_start"])
        self.assertEqual("http://mail.localhost:8080/", status["url"])

    @patch("odoo_manager_web.container_status")
    def test_status_without_docker_does_not_query_containers(self, container_status):
        status = web.mailpit_status({"running": False}, {"running": False, "http_port": 80})

        container_status.assert_not_called()
        self.assertFalse(status["can_start"])


class AppUpdateTests(unittest.TestCase):
    def setUp(self):
        web.APP_UPDATE.update(checked_at=None, value=None)
        self.addCleanup(web.APP_UPDATE.update, checked_at=None, value=None)

    @patch("odoo_manager_web.APP_VERSION", "0.9.0")
    @patch("odoo_manager_web.project_service")
    def test_a_newer_gitlab_release_is_reported_and_cached(self, project_service):
        service = project_service.return_value
        service.git.side_effect = lambda *args: ["git", *args]
        service.capture.return_value = (0, "aaaa\trefs/tags/app-v0.10.0-build1\n")

        first = web.app_update_payload()
        second = web.app_update_payload()

        self.assertTrue(first["update_available"])
        self.assertEqual("0.10.0", first["latest"])
        self.assertIs(first, second)
        service.capture.assert_called_once()
        self.assertIn(web.RELEASES_REPOSITORY, service.capture.call_args.args[0])

    @patch("odoo_manager_web.project_service")
    def test_an_unreachable_gitlab_reports_nothing_but_explains_why(self, project_service):
        project_service.return_value.capture.return_value = (128, "Permission denied (publickey).")

        update = web.app_update_payload()

        self.assertFalse(update["update_available"])
        self.assertFalse(update["checked"])
        self.assertIn("clé SSH", update["error"])
        self.assertEqual(web.RELEASES_PAGE, update["url"])
        self.assertIsInstance(update["checked_at"], int)

    @patch("odoo_manager_web.APP_VERSION", "0.9.0")
    @patch("odoo_manager_web.project_service")
    def test_a_requested_check_rereads_gitlab_but_not_twice_in_a_row(self, project_service):
        service = project_service.return_value
        service.git.side_effect = lambda *args: ["git", *args]
        service.capture.return_value = (0, "aaaa\trefs/tags/app-v0.9.0-build1\n")
        web.app_update_payload()
        # Le cache de six heures servirait cette lecture ; le bouton, lui, relit GitLab.
        service.capture.return_value = (0, "bbbb\trefs/tags/app-v0.10.0-build1\n")
        web.APP_UPDATE["checked_at"] -= web.APP_UPDATE_FORCE_MIN_SECONDS + 1

        self.assertFalse(web.app_update_payload()["update_available"])
        refreshed = web.app_update_payload(force=True)
        again = web.app_update_payload(force=True)

        self.assertTrue(refreshed["update_available"])
        self.assertIs(refreshed, again)
        self.assertEqual(2, service.capture.call_count)

    def test_the_route_forwards_the_refresh_request(self):
        with patch("odoo_manager_web.app_update_payload", return_value={"ok": True}) as payload:
            web.app_update_view(RouteRequest(None, {}, {"refresh": ["1"]}))
            web.app_update_view(RouteRequest(None, {}, {}))
        self.assertEqual([call(force=True), call(force=False)], payload.call_args_list)


class ProjectCreationPrerequisitesTests(unittest.TestCase):
    @patch("odoo_manager_web.find_wsl_executable_distribution", return_value="Ubuntu-24.04")
    @patch("odoo_manager_web.host_executable_available", return_value=True)
    @patch("odoo_manager_web.platform_id", return_value="windows")
    @patch("odoo_manager_web.run_capture")
    def test_wsl_workspace_uses_git_and_ssh_from_detected_distribution(
        self,
        run_capture,
        _platform,
        _host_available,
        _wsl_available,
    ):
        def capture(command, **_kwargs):
            if "git" in command and "--version" in command:
                return 0, "git version 2.50.1"
            if "find" in " ".join(command):
                return 0, "/home/demo/.ssh/id_ed25519.pub"
            return 0, ""

        run_capture.side_effect = capture
        previous_workspace = web.WORKSPACE
        previous_settings = web.SETTINGS
        try:
            workspace = r"\\wsl.localhost\Ubuntu-24.04\home\demo\Odoo-projects"
            web.SETTINGS = ManagerSettings.from_dict({"execution_mode": "native"}, workspace)
            web.WORKSPACE = Path(workspace)

            payload = web.project_creation_prerequisites()
        finally:
            web.WORKSPACE = previous_workspace
            web.SETTINGS = previous_settings

        self.assertTrue(payload["git_available"])
        self.assertEqual(payload["ssh_keys"], ["id_ed25519.pub"])
        self.assertEqual(payload["tool_environment"], "WSL (Ubuntu-24.04)")
        git_command = next(
            command for command in (call.args[0] for call in run_capture.call_args_list) if "git" in command
        )
        self.assertEqual(git_command[:5], ["wsl.exe", "-d", "Ubuntu-24.04", "--exec", "git"])

    @patch("odoo_manager_web.run_capture", return_value=(0, "git version 2.50.0"))
    @patch("odoo_manager_web.Path.home")
    def test_reports_git_workspace_and_public_keys_without_reading_private_key(self, home, _run_capture):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            ssh = root / ".ssh"
            ssh.mkdir()
            (ssh / "id_ed25519.pub").write_text("ssh-ed25519 public", encoding="utf-8")
            (ssh / "id_ed25519").write_text("private", encoding="utf-8")
            home.return_value = root
            previous_workspace = web.WORKSPACE
            try:
                web.WORKSPACE = root
                payload = web.project_creation_prerequisites()
            finally:
                web.WORKSPACE = previous_workspace

        self.assertTrue(payload["git_available"])
        self.assertTrue(payload["ssh_key_present"])
        self.assertEqual(payload["ssh_keys"], ["id_ed25519.pub"])

    @patch("odoo_manager_web.run_capture")
    @patch("odoo_manager_web.resolve_executable", return_value="ssh-keygen")
    @patch("odoo_manager_web.executable_available", return_value=True)
    @patch("odoo_manager_web.Path.home")
    def test_generates_ed25519_key_and_returns_only_public_material(
        self,
        home,
        _available,
        _resolve,
        run_capture,
    ):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            home.return_value = root

            def generate(command, **_kwargs):
                key_path = Path(command[command.index("-f") + 1])
                key_path.write_text("PRIVATE", encoding="utf-8")
                key_path.with_suffix(".pub").write_text(
                    "ssh-ed25519 AAAATEST chef.projet@sudokeys.com\n",
                    encoding="utf-8",
                )
                return 0, "generated"

            run_capture.side_effect = generate
            payload = web.generate_ssh_key("chef.projet@sudokeys.com")

        self.assertTrue(payload["created"])
        self.assertEqual(payload["name"], "id_ed25519.pub")
        self.assertTrue(payload["public_key"].startswith("ssh-ed25519 "))
        self.assertNotIn("PRIVATE", str(payload))

    @patch("odoo_manager_web.run_capture")
    @patch("odoo_manager_web.Path.home")
    def test_existing_private_key_is_never_overwritten(self, home, run_capture):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            ssh = root / ".ssh"
            ssh.mkdir()
            (ssh / "id_ed25519").write_text("PRIVATE", encoding="utf-8")
            home.return_value = root

            with self.assertRaisesRegex(RuntimeError, "Aucun fichier n'a été écrasé"):
                web.generate_ssh_key()

        run_capture.assert_not_called()

    @patch("odoo_manager_web.run_capture")
    @patch("odoo_manager_web.resolve_executable", return_value="ssh-keygen")
    @patch("odoo_manager_web.executable_available", return_value=True)
    @patch("odoo_manager_web.ssh_runtime", return_value={"kind": "native"})
    @patch("odoo_manager_web.Path.home")
    def test_regeneration_backs_up_the_previous_key_pair(self, home, _runtime, _available, _resolve, run_capture):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            ssh = root / ".ssh"
            ssh.mkdir()
            (ssh / "id_ed25519").write_text("OLD PRIVATE", encoding="utf-8")
            (ssh / "id_ed25519.pub").write_text("ssh-ed25519 AAAAOLD old@sudokeys.com\n", encoding="utf-8")
            home.return_value = root

            def generate(command, **_kwargs):
                key_path = Path(command[command.index("-f") + 1])
                self.assertFalse(key_path.exists())
                key_path.write_text("NEW PRIVATE", encoding="utf-8")
                key_path.with_suffix(".pub").write_text("ssh-ed25519 AAAANEW new@sudokeys.com\n", encoding="utf-8")
                return 0, "generated"

            run_capture.side_effect = generate
            payload = web.generate_ssh_key("new@sudokeys.com", replace=True)

            backup = Path(payload["backup"])
            self.assertEqual((backup / "id_ed25519").read_text(encoding="utf-8"), "OLD PRIVATE")
            self.assertIn("AAAAOLD", (backup / "id_ed25519.pub").read_text(encoding="utf-8"))
            self.assertEqual(backup.parent, ssh / web.SSH_KEY_BACKUP_DIRNAME)

        self.assertIn("AAAANEW", payload["public_key"])
        self.assertNotIn("PRIVATE", str(payload))

    @patch("odoo_manager_web.run_capture")
    @patch("odoo_manager_web.ssh_runtime", return_value={"kind": "native"})
    @patch("odoo_manager_web.Path.home")
    def test_existing_key_is_returned_without_replace(self, home, _runtime, run_capture):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            ssh = root / ".ssh"
            ssh.mkdir()
            (ssh / "id_ed25519.pub").write_text("ssh-ed25519 AAAAOLD old@sudokeys.com\n", encoding="utf-8")
            home.return_value = root

            payload = web.generate_ssh_key()

        self.assertFalse(payload["created"])
        run_capture.assert_not_called()


class GitInstallationTests(unittest.TestCase):
    class LogJob:
        def __init__(self):
            self.lines = []

        def add(self, line):
            self.lines.append(line)

    @patch("odoo_manager_web.run_stream", return_value=0)
    @patch("odoo_manager_web.run_capture")
    @patch("odoo_manager_web.resolve_executable")
    @patch("odoo_manager_web.executable_available", return_value=True)
    @patch("odoo_manager_web.platform_id", return_value="windows")
    def test_installs_git_with_noninteractive_winget_command(
        self,
        _platform,
        _available,
        resolve,
        capture,
        stream,
    ):
        resolve.side_effect = lambda executable, _settings: executable
        capture.side_effect = [(127, "missing"), (0, "git version 2.51.0")]
        job = self.LogJob()

        web.install_git_job(job)

        command = stream.call_args.args[1]
        self.assertEqual(command[:5], ["winget", "install", "--id", "Git.Git", "--exact"])
        self.assertIn("--silent", command)
        self.assertIn("--disable-interactivity", command)
        self.assertIn("git version 2.51.0", job.lines)

    @patch("odoo_manager_web.run_stream", return_value=0)
    @patch("odoo_manager_web.run_capture")
    @patch("odoo_manager_web.platform_id", return_value="windows")
    def test_installs_git_inside_distribution_selected_by_workspace(self, _platform, capture, stream):
        capture.side_effect = [(127, "missing"), (0, "git version 2.51.0")]
        previous_workspace = web.WORKSPACE
        previous_settings = web.SETTINGS
        try:
            workspace = r"\\wsl.localhost\Debian\home\demo\Odoo-projects"
            web.SETTINGS = ManagerSettings.from_dict({}, workspace)
            web.WORKSPACE = Path(workspace)
            job = self.LogJob()

            web.install_git_job(job)
        finally:
            web.WORKSPACE = previous_workspace
            web.SETTINGS = previous_settings

        command = stream.call_args.args[1]
        self.assertEqual(command[:7], ["wsl.exe", "-d", "Debian", "-u", "root", "--exec", "sh"])
        self.assertIn("apt-get install -y git openssh-client", command[-1])


class DiagnosticModuleTests(unittest.TestCase):
    class LogJob:
        def __init__(self):
            self.lines = []

        def add(self, line):
            self.lines.append(line)

    def test_studio_customization_is_not_reported_as_missing_code(self):
        states = {"studio_customization": {"state": "installed"}}

        missing = web.modules_missing_from_code(states, set(), {"installed"})

        self.assertEqual(missing, [])

    def test_distinguishes_missing_pending_modules_from_available_modules(self):
        states = {
            "missing_dependency": {"state": "to upgrade"},
            "available_custom": {"state": "to upgrade"},
            "installed_missing": {"state": "installed"},
        }

        missing = web.modules_missing_from_code(
            states,
            {"available_custom"},
            web.TRANSIENT_MODULE_STATES,
        )

        self.assertEqual(missing, ["missing_dependency"])

    def test_filestore_count_only_includes_referenced_files_that_are_present(self):
        stats, missing = web.filestore_summary(
            ["aa/referenced", "bb/missing", "aa/referenced"],
            {"aa/referenced", "cc/orphan"},
        )

        self.assertEqual(stats["referenced"], 3)
        self.assertEqual(stats["referenced_unique"], 2)
        self.assertEqual(stats["actual"], 1)
        self.assertEqual(stats["physical_total"], 2)
        self.assertEqual(stats["missing"], 1)
        self.assertEqual(missing, ["bb/missing"])

    def test_project_diagnostics_reads_databases_in_parallel_and_keeps_their_order(self):
        # Les trois bases doivent être lues en même temps, sans quoi la barrière expire ;
        # la première finit la dernière, et le rapport garde pourtant l'ordre de PostgreSQL.
        barrier = threading.Barrier(3, timeout=5)
        delays = {"db_1": 0.2, "db_2": 0.1, "db_3": 0.0}

        def states(project, db_name, check_container=True):
            self.assertFalse(check_container, "PostgreSQL vient d'être contrôlé : pas de docker inspect par base")
            barrier.wait()
            time.sleep(delays[db_name])
            return {} if db_name == "db_2" else {"ghost": {"state": "installed"}}

        with (
            patch.object(web, "validate_project", side_effect=lambda project: project),
            patch.object(web, "docker_available", return_value=(True, "")),
            patch.object(
                web, "container_statuses", return_value={"odoo-DEMO": "running", "postgresql-DEMO": "running"}
            ),
            patch.object(web, "container_status", side_effect=AssertionError("un seul docker ps suffit")),
            patch.object(web, "module_dirs", return_value=[]),
            patch.object(
                web, "list_databases_for", return_value=["db_1", "db_2", "postgres", "db_3"]
            ) as list_databases,
            patch.object(web, "installed_modules", side_effect=states),
            patch.object(web, "ignored_missing_modules", return_value=set()),
            patch.object(web, "db_query_lines", return_value=[]),
            patch.object(web, "filestore_files", side_effect=lambda project, db: (set(), Path("/filestore") / db)),
        ):
            diagnostics = web.project_diagnostics("DEMO")

        list_databases.assert_called_once_with("DEMO", check_container=False)
        self.assertEqual(["db_1", "db_2", "db_3"], [database["name"] for database in diagnostics["databases"]])
        self.assertEqual(
            [
                "Modules installés absents du code dans db_1",
                "Impossible de lire les modules de db_2",
                "Modules installés absents du code dans db_3",
            ],
            [issue["title"] for issue in diagnostics["issues"]],
        )
        self.assertEqual([], diagnostics["databases"][1]["issues"], "l'échec de lecture reste au niveau du projet")

    def test_project_diagnostics_can_be_limited_to_one_database(self):
        with (
            patch.object(web, "validate_project", side_effect=lambda project: project),
            patch.object(web, "docker_available", return_value=(True, "")),
            patch.object(
                web, "container_statuses", return_value={"odoo-DEMO": "running", "postgresql-DEMO": "running"}
            ),
            patch.object(web, "module_dirs", return_value=[]),
            patch.object(web, "list_databases_for", return_value=["db_1", "postgres", "db_2"]),
            patch.object(web, "installed_modules", return_value={}) as installed,
            patch.object(web, "ignored_missing_modules", return_value=set()),
            patch.object(web, "db_query_lines", return_value=[]),
            patch.object(web, "filestore_files", side_effect=lambda project, db: (set(), Path("/filestore") / db)),
        ):
            diagnostics = web.project_diagnostics("DEMO", only_db="db_2")

        self.assertEqual(["db_2"], [database["name"] for database in diagnostics["databases"]])
        self.assertEqual({"db_2"}, {call.args[1] for call in installed.call_args_list})

    def test_database_list_flags_cut_restores_but_not_the_one_being_loaded(self):
        answers = {"aca_05102026": "16.0.1.3|0", "aca_ok": "16.0.1.3|4812", "loading": "16.0.1.3|0", "other": ""}

        def capture(command, timeout=8, **_kwargs):
            return 0, answers[command[command.index("-d") + 1]]

        with (
            patch.object(web, "container_status", return_value="running"),
            patch.object(web, "run_capture", side_effect=capture),
            patch.object(web, "databases_being_restored", return_value={"loading"}),
        ):
            versions, incomplete = web.database_base_versions(
                "DEMO", ["postgres", "aca_05102026", "aca_ok", "loading", "other"]
            )

        self.assertEqual(["aca_05102026"], incomplete)
        self.assertEqual({"aca_05102026", "aca_ok", "loading"}, set(versions))

    def test_a_database_whose_restore_was_cut_is_reported_as_incomplete(self):
        def query(project, db_name, sql, timeout=18):
            if sql == web.RESTORE_COMPLETENESS_SQL:
                return ["0"] if db_name == "aca_05102026" else ["4812"]
            return []

        with (
            patch.object(web, "installed_modules", return_value={"base": {"state": "installed"}}),
            patch.object(web, "ignored_missing_modules", return_value=set()),
            patch.object(web, "db_query_lines", side_effect=query),
            patch.object(web, "filestore_files", side_effect=lambda project, db: (set(), Path("/filestore") / db)),
        ):
            _info, cut = web.database_diagnostics("DEMO", "aca_05102026", {"base"})
            _info, complete = web.database_diagnostics("DEMO", "aca_ok", {"base"})

        self.assertEqual(
            ["Base aca_05102026 incomplète : sa restauration s'est arrêtée avant la fin"], [i["title"] for i in cut]
        )
        self.assertEqual([], complete)

    def test_available_update_list_excludes_missing_and_uninstalled_modules(self):
        states = {
            "base": {"state": "installed"},
            "protexodoo": {"state": "to upgrade"},
            "auto_backup": {"state": "installed"},
            "not_installed": {"state": "uninstalled"},
        }

        modules = web.available_update_modules(
            "DEMO",
            "demo",
            states=states,
            available_names={"base", "protexodoo", "not_installed"},
            excluded_names={"protexodoo"},
        )

        self.assertEqual(modules, ["base"])

    def test_incomplete_filestore_is_a_bounded_nonblocking_warning(self):
        missing = [f"00/file-{index}" for index in range(12)]

        issue = web.filestore_diagnostic_issue("demo", "/workspace/demo/filestore", missing)

        self.assertEqual(issue["severity"], "warning")
        self.assertIn("non bloquant", issue["title"])
        self.assertIn("pas nécessaire de télécharger", issue["details"])
        self.assertEqual(issue["items"][:5], missing[:5])
        self.assertEqual(issue["items"][-1], "... 7 autre(s) fichier(s) manquant(s) non affiché(s)")

    def test_local_ignore_allows_an_absent_dependency_chain_selected_together(self):
        states = {
            "auto_backup": {"state": "to upgrade"},
            "auto_backup_sh": {"state": "to upgrade"},
            "protexodoo": {"state": "to upgrade"},
        }

        candidates, invalid, automatic = web.local_ignore_plan(
            states,
            {"protexodoo"},
            {"auto_backup", "auto_backup_sh"},
            [("auto_backup_sh", "auto_backup")],
        )

        self.assertEqual(candidates, ["auto_backup", "auto_backup_sh"])
        self.assertEqual(invalid, [])
        self.assertEqual(automatic, [])

    def test_local_ignore_automatically_excludes_an_active_dependent_module(self):
        states = {
            "account_invoice_margin": {"state": "to upgrade"},
            "protexodoo": {"state": "to upgrade"},
        }

        candidates, invalid, automatic = web.local_ignore_plan(
            states,
            {"protexodoo"},
            {"account_invoice_margin"},
            [("protexodoo", "account_invoice_margin")],
        )

        self.assertEqual(candidates, ["account_invoice_margin"])
        self.assertEqual(invalid, [])
        self.assertEqual(automatic, ["protexodoo"])

    def test_local_ignore_only_accepts_requested_modules_with_missing_code(self):
        states = {
            "protexodoo": {"state": "to upgrade"},
            "protex_studio": {"state": "to upgrade"},
        }

        candidates, invalid, automatic = web.local_ignore_plan(
            states,
            {"protexodoo", "protex_studio"},
            {"protexodoo", "protex_studio"},
            [("protex_studio", "protexodoo")],
        )

        self.assertEqual(candidates, [])
        self.assertEqual(invalid, ["protex_studio", "protexodoo"])
        self.assertEqual(automatic, [])

    def test_local_ignore_cascades_through_multiple_active_dependents(self):
        states = {
            "product_sequence": {"state": "to upgrade"},
            "emph_base": {"state": "to upgrade"},
            "emph_sale": {"state": "installed"},
        }

        candidates, invalid, automatic = web.local_ignore_plan(
            states,
            {"emph_base", "emph_sale"},
            {"product_sequence"},
            [("emph_base", "product_sequence"), ("emph_sale", "emph_base")],
        )

        self.assertEqual(candidates, ["product_sequence"])
        self.assertEqual(invalid, [])
        self.assertEqual(automatic, ["emph_base", "emph_sale"])

    def test_local_ignore_accepts_dependency_of_an_already_excluded_module(self):
        states = {
            "account_invoice_margin": {"state": "to upgrade"},
            "protexodoo": {"state": "installed"},
        }

        candidates, invalid, automatic = web.local_ignore_plan(
            states,
            {"protexodoo"},
            {"account_invoice_margin"},
            [("protexodoo", "account_invoice_margin")],
            already_excluded={"protexodoo"},
        )

        self.assertEqual(candidates, ["account_invoice_margin"])
        self.assertEqual(invalid, [])
        self.assertEqual(automatic, [])

    def test_local_ignored_modules_are_persisted_per_workspace_project_and_database(self):
        with tempfile.TemporaryDirectory() as directory:
            overrides = Path(directory) / "local_module_overrides.json"
            with (
                patch.object(web, "LOCAL_MODULE_OVERRIDES", overrides),
                patch.object(web, "WORKSPACE", Path("/workspace-a")),
            ):
                web.remember_ignored_missing_modules("DEMO", "demo", ["auto_backup"])
                web.remember_ignored_missing_modules("DEMO", "demo", ["auto_backup_sh"])

                self.assertEqual(
                    web.ignored_missing_modules("DEMO", "demo"),
                    {"auto_backup", "auto_backup_sh"},
                )
                self.assertEqual(web.ignored_missing_modules("DEMO", "other"), set())

    @patch("odoo_manager_web.remember_ignored_missing_modules")
    @patch("odoo_manager_web.db_query_lines")
    @patch("odoo_manager_web.module_dirs")
    @patch("odoo_manager_web.installed_modules")
    @patch("odoo_manager_web.container_status", return_value="running")
    @patch("odoo_manager_web.validate_project", return_value="DEMO")
    def test_cancel_missing_operations_updates_only_transient_rows(
        self,
        _validate_project,
        _container_status,
        installed_modules,
        module_dirs,
        db_query_lines,
        remember_ignored,
    ):
        installed_modules.return_value = {
            "auto_backup": {"state": "to upgrade"},
            "auto_backup_sh": {"state": "to upgrade"},
            "protexodoo": {"state": "to upgrade"},
        }
        module_dirs.return_value = [Path("/addons/protexodoo")]
        db_query_lines.side_effect = [
            ["auto_backup_sh|auto_backup"],
            ["auto_backup|installed", "auto_backup_sh|installed"],
        ]
        job = self.LogJob()

        web.cancel_missing_module_operations_job(job, "DEMO", "demo", "auto_backup,auto_backup_sh")

        update_query = db_query_lines.call_args_list[1].args[2]
        self.assertIn("state in ('to install','to upgrade','to remove')", update_query)
        self.assertIn("state in ('installed','uninstalled')", update_query)
        self.assertNotIn("delete", update_query.lower())
        remember_ignored.assert_called_once_with("DEMO", "demo", ["auto_backup", "auto_backup_sh"])
        self.assertIn("Aucune donnée métier", "\n".join(job.lines))

    @patch("odoo_manager_web.remember_ignored_missing_modules")
    @patch("odoo_manager_web.db_query_lines")
    @patch("odoo_manager_web.module_dirs")
    @patch("odoo_manager_web.installed_modules")
    @patch("odoo_manager_web.container_status", return_value="running")
    @patch("odoo_manager_web.validate_project", return_value="DEMO")
    def test_cancel_missing_operations_resets_and_excludes_dependents_automatically(
        self,
        _validate_project,
        _container_status,
        installed_modules,
        module_dirs,
        db_query_lines,
        remember_ignored,
    ):
        installed_modules.return_value = {
            "product_sequence": {"state": "to upgrade"},
            "emph_base": {"state": "to upgrade"},
        }
        module_dirs.return_value = [Path("/addons/emph_base")]
        db_query_lines.side_effect = [
            ["emph_base|product_sequence"],
            ["emph_base|installed", "product_sequence|installed"],
        ]
        job = self.LogJob()

        web.cancel_missing_module_operations_job(job, "DEMO", "demo", "product_sequence")

        update_query = db_query_lines.call_args_list[1].args[2]
        self.assertIn("'emph_base'", update_query)
        self.assertIn("'product_sequence'", update_query)
        remember_ignored.assert_called_once_with("DEMO", "demo", ["emph_base", "product_sequence"])
        self.assertIn("Dépendants exclus automatiquement", "\n".join(job.lines))


class DatabaseNeutralizationTests(unittest.TestCase):
    class LogJob:
        def __init__(self):
            self.lines = []

        def add(self, line):
            self.lines.append(line)

    @patch("odoo_manager_web.list_databases_for", return_value=["postgres", "demo"])
    @patch("odoo_manager_web.project_service")
    @patch("odoo_manager_web.validate_project", return_value="DEMO")
    def test_neutralize_delegates_to_the_odoo_engine(
        self,
        _validate_project,
        project_service,
        _list_databases,
    ):
        job = self.LogJob()

        web.neutralize_database_job(job, "DEMO", "demo")

        project_service.return_value.run_odoo_neutralize_command.assert_called_once_with(
            "DEMO",
            "demo",
            log=job.add,
        )

    @patch("odoo_manager_web.list_databases_for", return_value=["postgres"])
    @patch("odoo_manager_web.validate_project", return_value="DEMO")
    def test_neutralize_rejects_an_unknown_database(self, _validate_project, _list_databases):
        job = self.LogJob()

        with self.assertRaisesRegex(ValueError, "n'existe plus"):
            web.neutralize_database_job(job, "DEMO", "demo")

    @patch("odoo_manager_web.post_form_no_redirect")
    @patch("odoo_manager_web.drop_partial_database")
    @patch("odoo_manager_web.list_databases_for", return_value=["postgres", "demo"])
    @patch("odoo_manager_web.validate_project", return_value="DEMO")
    def test_drop_database_goes_straight_to_postgres_without_odoo(
        self, _validate_project, _list_databases, drop_partial, post_form
    ):
        # Base cassée ou Traefik qui ne voit plus le projet (HTTP 404) : la suppression ne dépend plus d'Odoo.
        job = self.LogJob()
        with tempfile.TemporaryDirectory() as temporary, patch.object(web, "WORKSPACE", Path(temporary)):
            web.drop_database_job(job, "DEMO", "demo")

        drop_partial.assert_called_once_with(job, "DEMO", "demo")
        post_form.assert_not_called()

    @patch("odoo_manager_web.drop_partial_database")
    @patch("odoo_manager_web.list_databases_for", return_value=["postgres", "demo"])
    @patch("odoo_manager_web.validate_project", return_value="DEMO")
    def test_drop_database_removes_the_filestore_left_by_a_stopped_project(
        self, _validate_project, _list_databases, _drop_partial
    ):
        job = self.LogJob()
        with tempfile.TemporaryDirectory() as temporary, patch.object(web, "WORKSPACE", Path(temporary)):
            filestore = Path(temporary) / "DEMO" / "odoo_data" / "filestore" / "demo" / "ab"
            filestore.mkdir(parents=True)
            (filestore / "abcdef").write_bytes(b"attachment")

            web.drop_database_job(job, "DEMO", "demo", "ancien master password ignoré")

            self.assertFalse(filestore.parent.exists())

    def test_project_creation_formats_the_name_and_refuses_a_homonym_in_another_case(self):
        with (
            patch.object(web, "project_dirs", return_value=["AKAAZ"]),
            patch.object(web, "WORKSPACE", Path("/nowhere")),
        ):
            job = web.create_project_action({"name": "Client V19", "version": "19.0"})
            self.assertEqual("client_v19", job.project)
            self.assertEqual("Créer le projet client_v19", job.title)
            with self.assertRaisesRegex(ValueError, "Le projet AKAAZ existe déjà"):
                web.create_project_action({"name": "akaaz", "version": "19.0"})
        with web.JOBS_LOCK:
            web.JOBS.pop(job.id, None)

    @patch("odoo_manager_web.job_control.sleep")
    @patch("odoo_manager_web.clear_project_module_cache")
    @patch("odoo_manager_web.post_form_no_redirect", return_value=(303, ""))
    @patch("odoo_manager_web.project_url", return_value="http://demo.localhost/")
    @patch("odoo_manager_web.project_service")
    @patch("odoo_manager_web.list_databases_for", side_effect=[["postgres"], ["postgres", "test_v20"]] * 2)
    @patch("odoo_manager_web.validate_project", return_value="DEMO")
    def test_create_database_sends_demo_only_when_enabled(
        self, _validate_project, _list_databases, service, _project_url, post_form, _clear_cache, _sleep
    ):
        service.return_value.project_url.return_value = "http://dev.demo.localhost/"
        # Odoo 20 lit « demo » avec str2bool : une valeur vide y est refusée en HTTP 422.
        web.create_database_job(Mock(), "DEMO", "test_v20", "secret", "admin", "admin", "fr_FR", "FR", False)
        self.assertNotIn("demo", post_form.call_args.args[1])
        # Base neuve : sans report.url, wkhtmltopdf ne joint pas l'adresse du projet depuis le conteneur.
        service.return_value.run_postgres_sql.assert_called_once_with(
            "DEMO", "test_v20", database_restore.restored_urls_sql("http://dev.demo.localhost")
        )

        web.create_database_job(Mock(), "DEMO", "test_v20", "secret", "admin", "admin", "fr_FR", "FR", True)
        self.assertEqual(post_form.call_args.args[1]["demo"], "on")

    @patch("odoo_manager_web.job_control.sleep")
    @patch("odoo_manager_web.clear_project_module_cache")
    @patch("odoo_manager_web.post_form_no_redirect", return_value=(303, ""))
    @patch("odoo_manager_web.project_odoo_version", return_value="18.0")
    @patch("odoo_manager_web.project_url", return_value="http://demo.localhost/")
    @patch("odoo_manager_web.project_service")
    @patch(
        "odoo_manager_web.list_databases_for",
        side_effect=[["postgres", "demo"], ["postgres", "demo"], ["postgres", "demo", "demo_copy"]],
    )
    @patch("odoo_manager_web.validate_project", return_value="DEMO")
    def test_duplicate_database_posts_to_odoo_and_neutralizes_the_copy(
        self,
        _validate_project,
        _list_databases,
        project_service,
        _project_url,
        _version,
        post_form,
        clear_cache,
        _sleep,
    ):
        job = self.LogJob()

        web.duplicate_database_job(job, "DEMO", "demo", "demo_copy", "secret")

        post_form.assert_called_once_with(
            "http://demo.localhost/web/database/duplicate",
            {"master_pwd": "secret", "name": "demo", "new_name": "demo_copy", "neutralize_database": "on"},
            timeout=2 * 60 * 60,
        )
        service = project_service.return_value
        service.start_odoo_server.assert_called_once_with("DEMO", log=job.add, disable_cron=True)
        service.run_odoo_neutralize_command.assert_called_once_with("DEMO", "demo_copy", log=job.add)
        clear_cache.assert_called_once_with("DEMO")
        self.assertEqual(job.result, {"kind": "database_creation", "database": "demo_copy"})

    @patch("odoo_manager_web.job_control.sleep")
    @patch("odoo_manager_web.clear_project_module_cache")
    @patch("odoo_manager_web.post_form_no_redirect", return_value=(303, ""))
    @patch("odoo_manager_web.project_url", return_value="http://demo.localhost/")
    @patch("odoo_manager_web.project_service")
    @patch(
        "odoo_manager_web.list_databases_for",
        side_effect=[["postgres", "demo"], ["postgres", "demo"], ["postgres", "demo", "demo_copy"]],
    )
    @patch("odoo_manager_web.validate_project", return_value="DEMO")
    def test_duplicate_database_without_neutralization_keeps_the_server_running(
        self, _validate_project, _list_databases, project_service, _project_url, post_form, _clear_cache, _sleep
    ):
        job = self.LogJob()

        web.duplicate_database_job(job, "DEMO", "demo", "demo_copy", "secret", neutralize=False)

        post_form.assert_called_once_with(
            "http://demo.localhost/web/database/duplicate",
            {"master_pwd": "secret", "name": "demo", "new_name": "demo_copy"},
            timeout=2 * 60 * 60,
        )
        project_service.return_value.stop_odoo_server.assert_not_called()
        project_service.return_value.run_odoo_neutralize_command.assert_not_called()

    @patch("odoo_manager_web.project_odoo_version", return_value="15.0")
    @patch(
        "odoo_manager_web.post_form_no_redirect",
        return_value=(200, '<div class="alert alert-danger">Access Denied</div>'),
    )
    @patch("odoo_manager_web.project_url", return_value="http://demo.localhost/")
    @patch("odoo_manager_web.project_service")
    @patch("odoo_manager_web.list_databases_for", return_value=["postgres", "demo"])
    @patch("odoo_manager_web.validate_project", return_value="DEMO")
    def test_duplicate_database_reports_odoo_refusal_and_restores_the_normal_server(
        self, _validate_project, _list_databases, project_service, _project_url, post_form, _version
    ):
        job = self.LogJob()

        with self.assertRaisesRegex(RuntimeError, "Access Denied"):
            web.duplicate_database_job(job, "DEMO", "demo", "demo_copy", "wrong")

        # Odoo 15 ne connaît pas l'option : la neutralisation repose sur la seconde passe.
        self.assertNotIn("neutralize_database", post_form.call_args.args[1])
        service = project_service.return_value
        self.assertEqual(service.start_odoo_server.call_args_list[-1], call("DEMO", log=job.add))

    @patch("odoo_manager_web.project_service")
    @patch("odoo_manager_web.list_databases_for", return_value=["postgres", "demo", "demo_copy"])
    @patch("odoo_manager_web.validate_project", return_value="DEMO")
    def test_duplicate_database_rejects_an_existing_target(self, _validate_project, _list_databases, _service):
        job = self.LogJob()

        with self.assertRaisesRegex(RuntimeError, "existe déjà"):
            web.duplicate_database_job(job, "DEMO", "demo", "demo_copy", "secret")

    @patch("odoo_manager_web.list_databases_for", return_value=["postgres"])
    @patch("odoo_manager_web.validate_project", return_value="DEMO")
    def test_drop_database_rejects_an_unknown_database(self, _validate_project, _list_databases):
        job = self.LogJob()

        with self.assertRaisesRegex(ValueError, "n'existe plus"):
            web.drop_database_job(job, "DEMO", "demo", "secret")

    @patch("odoo_manager_web.normalize_module_layout_for_action")
    @patch("odoo_manager_web.project_service")
    @patch("odoo_manager_web.validate_project", return_value="DEMO")
    def test_translation_reset_updates_modules_with_i18n_overwrite(
        self, _validate_project, project_service, _normalize
    ):
        job = self.LogJob()

        web.reset_module_translations_job(job, "DEMO", "demo", "sale_custom,stock_custom")

        project_service.return_value.run_odoo_module_command.assert_called_once_with(
            "DEMO",
            "demo",
            "sale_custom,stock_custom",
            option="-u",
            # Journal relayé vers l'action en gardant les lignes de la commande (collisions de données).
            log=ANY,
            overwrite_translations=True,
            restart=True,
        )

    @patch("odoo_manager_web.list_databases_for", return_value=["postgres", "demo"])
    @patch("odoo_manager_web.project_service")
    @patch("odoo_manager_web.validate_project", return_value="DEMO")
    def test_assets_job_delegates_to_odoo_shell(self, _validate_project, project_service, _list_databases):
        job = self.LogJob()

        web.regenerate_assets_job(job, "DEMO", "demo")

        project_service.return_value.run_odoo_regenerate_assets.assert_called_once_with("DEMO", "demo", log=job.add)

    @patch("odoo_manager_web.list_databases_for", return_value=["postgres", "demo"])
    @patch("odoo_manager_web.project_service")
    @patch("odoo_manager_web.validate_project", return_value="DEMO")
    def test_all_translations_reset_job_validates_language_codes(
        self, _validate_project, project_service, _list_databases
    ):
        job = self.LogJob()

        web.reset_all_translations_job(job, "DEMO", "demo", "fr_FR,sr@latin,fr_FR")

        project_service.return_value.run_odoo_reset_all_translations.assert_called_once_with(
            "DEMO",
            "demo",
            ["fr_FR", "sr@latin"],
            log=job.add,
        )
        self.assertEqual([], web.validate_language_codes(""))
        with self.assertRaisesRegex(ValueError, "invalide"):
            web.validate_language_codes("fr_FR;rm -rf")

    @patch("odoo_manager_web.list_databases_for", return_value=["postgres", "demo"])
    @patch("odoo_manager_web.project_service")
    @patch("odoo_manager_web.validate_project", return_value="DEMO")
    def test_admin_password_reset_job_validates_password(self, _validate_project, project_service, _list_databases):
        job = self.LogJob()

        web.reset_admin_password_job(job, "DEMO", "demo", "admin")

        project_service.return_value.run_odoo_reset_admin_password.assert_called_once_with(
            "DEMO",
            "demo",
            "admin",
            log=job.add,
        )
        for invalid in ("", "   ", "a\nb", "x" * 129):
            with self.assertRaises(ValueError):
                web.validate_admin_password(invalid)

    @patch("odoo_manager_web.list_databases_for", return_value=["postgres", "demo"])
    @patch("odoo_manager_web.project_service")
    @patch("odoo_manager_web.validate_project", return_value="DEMO")
    def test_test_user_job_validates_login(self, _validate_project, project_service, _list_databases):
        job = self.LogJob()

        web.create_test_user_job(job, "DEMO", "demo", " recette ", True)

        project_service.return_value.run_odoo_create_test_user.assert_called_once_with(
            "DEMO", "demo", "recette", with_settings=True, log=job.add
        )
        self.assertEqual("qa.client@example.com", web.validate_test_user_login("qa.client@example.com"))
        for invalid in ("", "   ", "re cette", "a\nb", "x" * 65, "admin", "-recette"):
            with self.assertRaises(ValueError):
                web.validate_test_user_login(invalid)

    @patch("odoo_manager_web.list_databases_for", return_value=["postgres", "demo"])
    @patch("odoo_manager_web.project_service")
    @patch("odoo_manager_web.validate_project", return_value="DEMO")
    def test_expired_database_fix_job_delegates_to_odoo_shell(
        self, _validate_project, project_service, _list_databases
    ):
        job = self.LogJob()

        web.fix_expired_database_job(job, "DEMO", "demo")

        project_service.return_value.run_odoo_fix_expired_database.assert_called_once_with("DEMO", "demo", log=job.add)


class DockerEventsWiringTests(unittest.TestCase):
    def setUp(self):
        web.EVENT_WAKE.clear()
        web.EVENT_DOCKER_REFRESH.clear()

    def connected(self, value):
        return patch.object(type(web.DOCKER_EVENTS), "connected", new_callable=PropertyMock, return_value=value)

    def test_without_the_event_stream_the_loop_keeps_its_short_polling(self):
        with self.connected(False):
            self.assertEqual(web.EVENT_WATCH_INTERVAL_SECONDS, web.event_watch_timeout())

    def test_with_the_event_stream_the_loop_follows_the_docker_interval_up_to_its_ceiling(self):
        with self.connected(True), patch.object(web, "SETTINGS", ManagerSettings(docker_poll_interval=10)):
            self.assertEqual(10, web.event_watch_timeout())
        with self.connected(True), patch.object(web, "SETTINGS", ManagerSettings(docker_poll_interval=60)):
            self.assertEqual(web.EVENT_WATCH_IDLE_SECONDS, web.event_watch_timeout())

    def test_a_container_event_wakes_the_loop_and_a_cut_also_rereads_docker(self):
        web.on_docker_event("container start odoo-demo")
        self.assertTrue(web.EVENT_WAKE.is_set())
        self.assertFalse(web.EVENT_DOCKER_REFRESH.is_set())
        web.EVENT_WAKE.clear()
        web.on_docker_event("")
        self.assertTrue(web.EVENT_WAKE.is_set())
        self.assertTrue(web.EVENT_DOCKER_REFRESH.is_set())

    def test_an_odoo_container_started_outside_the_manager_gets_its_server_launched(self):
        with (
            patch.object(web, "project_dirs", return_value=["DEMO"]),
            patch.object(web, "JOBS", {}),
            patch.object(web, "Job") as job,
        ):
            web.start_odoo_after_external_start("container start odoo-DEMO")
            job.assert_called_once_with("Démarrer DEMO", web.start_project_job, ("DEMO",), project="DEMO")
            job.reset_mock()
            for line in ("container start postgresql-DEMO", "container die odoo-DEMO", "container start odoo-OTHER"):
                web.start_odoo_after_external_start(line)
            job.assert_not_called()

    def test_a_container_started_by_a_manager_action_is_left_to_that_action(self):
        running = Mock(project="DEMO", status="running")
        with (
            patch.object(web, "project_dirs", return_value=["DEMO"]),
            patch.object(web, "JOBS", {1: running}),
            patch.object(web, "Job") as job,
        ):
            self.assertIsNone(web.start_odoo_after_external_start("container start odoo-DEMO"))
        job.assert_not_called()

    def test_projects_on_for_more_than_eight_hours_are_stopped_unless_busy(self):
        now = 1_800_000_000
        old = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now - 9 * 3600))
        recent = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now - 3600))
        inspect = f"/odoo-OLD|{old}.1Z\n/postgresql-OLD|{old}.1Z\n/odoo-NEW|{recent}.1Z\n/odoo-BUSY|{old}.1Z\n"
        statuses = {"odoo-OLD": "running", "postgresql-OLD": "running", "odoo-NEW": "running", "odoo-BUSY": "running"}
        with (
            patch.object(web, "SETTINGS", ManagerSettings()),
            patch.object(web, "docker_available", return_value=(True, "")),
            patch.object(web, "project_dirs", return_value=["OLD", "NEW", "BUSY"]),
            patch.object(
                web, "container_statuses", side_effect=lambda names: {n: statuses.get(n, "exited") for n in names}
            ),
            patch.object(web, "run_capture", return_value=(0, inspect)),
            patch.object(web, "JOBS", {1: Mock(project="BUSY", status="running")}),
            patch.object(web, "Job") as job,
        ):
            web.auto_stop_projects(now=now)
        job.assert_called_once_with("Arrêter OLD", web.stop_project_job, ("OLD",), project="OLD")

    def test_resources_are_shares_of_the_whole_computer_with_start_time(self):
        service = Mock()
        service.docker_resources.return_value = (4 * 1024**3, 4)
        stats = "odoo-A|80%|1GiB / 4GiB\npostgresql-A|0%|1GiB / 4GiB\ntraefik|20%|1GiB / 4GiB\n"
        with (
            patch.object(web, "SETTINGS", ManagerSettings()),
            patch.object(web, "run_capture", return_value=(0, stats)),
            patch.object(web, "project_service", return_value=service),
            patch.object(web.performance, "host_resources", return_value={"memory": 16 * 1024**3, "cpus": 8}),
            patch.object(web, "project_dirs", return_value=["A"]),
            patch.object(web, "running_projects_started_at", return_value={"A": 1000.0}),
        ):
            payload = web.project_resources_payload()
        self.assertEqual(
            {"name": "A", "cpu_percent": 10.0, "memory": 2 * 1024**3, "memory_percent": 12.5, "started_at": 1000.0},
            payload["projects"][0],
        )
        self.assertEqual((12.5, 18.8), (payload["docker"]["cpu_percent"], payload["docker"]["memory_percent"]))
        self.assertEqual(8 * 3600, payload["auto_stop_after"])

    def test_automatic_stop_follows_the_chosen_duration(self):
        now = 1_800_000_000
        started = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now - 5 * 3600))
        with (
            patch.object(web, "docker_available", return_value=(True, "")),
            patch.object(web, "project_dirs", return_value=["A"]),
            patch.object(web, "container_statuses", return_value={"odoo-A": "running"}),
            patch.object(web, "run_capture", return_value=(0, f"/odoo-A|{started}.1Z\n")),
            patch.object(web, "JOBS", {}),
        ):
            for hours, stopped in ((4, True), (8, False)):
                with (
                    patch.object(web, "SETTINGS", ManagerSettings(auto_stop_hours=hours)),
                    patch.object(web, "Job") as job,
                ):
                    web.auto_stop_projects(now=now)
                self.assertEqual(stopped, job.called)

    def test_unknown_automatic_stop_duration_falls_back_to_eight_hours(self):
        self.assertEqual(8, ManagerSettings.from_dict({"auto_stop_hours": 3}, "/tmp").auto_stop_hours)
        self.assertEqual(12, ManagerSettings.from_dict({"auto_stop_hours": "12"}, "/tmp").auto_stop_hours)

    def test_automatic_stop_can_be_turned_off(self):
        with patch.object(web, "SETTINGS", ManagerSettings(auto_stop_projects=False)), patch.object(web, "Job") as job:
            self.assertEqual([], web.auto_stop_projects())
        job.assert_not_called()

    def test_a_finished_action_publishes_the_new_state_without_waiting(self):
        web.refresh_after_job()
        self.assertTrue(web.EVENT_WAKE.is_set())


class RemoteBackupRestoreTests(unittest.TestCase):
    def backup(self, size=1024):
        access = web.remote_backups.S3Access("https://s3.example.test", "AK", "SK")
        return web.remote_backups.RemoteBackup(
            access, "backups", "d__client__main__x__client_prod__2026-10-22__0300.zip", size, "", "client", "main", "db"
        )

    def run_job(self, download, free_bytes=10 * 1024**3):
        job = Mock()
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch("odoo_manager_web.validate_project", return_value="DEMO"),
            patch("odoo_manager_web.database_restore_staging_root", return_value=Path(temporary) / "DEMO"),
            patch("odoo_manager_web.shutil.disk_usage", return_value=Mock(free=free_bytes)),
            patch("odoo_manager_web.remote_backups.download_backup", side_effect=download),
            patch("odoo_manager_web.restore_database_job") as restore,
        ):
            try:
                web.restore_remote_backup_job(job, "DEMO", self.backup(), "demo_restore", False)
                error = None
            except BaseException as exc:
                error = exc
            left = list((Path(temporary) / "DEMO").glob("*"))
        return restore, error, left

    def test_downloads_into_staging_then_hands_the_file_to_the_restore(self):
        restore, error, _left = self.run_job(lambda backup, destination, **_kwargs: destination.write_bytes(b"zip"))

        self.assertIsNone(error)
        _job, project, path, filename, db_name = restore.call_args.args[:5]
        self.assertEqual((project, db_name), ("DEMO", "demo_restore"))
        self.assertEqual(filename, "d__client__main__x__client_prod__2026-10-22__0300.zip")
        self.assertTrue(path.name.endswith(filename))
        self.assertEqual(restore.call_args.kwargs, {"copy": True, "neutralize": False})

    def test_cancelled_download_leaves_no_partial_file(self):
        def download(backup, destination, **_kwargs):
            destination.write_bytes(b"partial")
            raise web.job_control.JobCancelled()

        restore, error, left = self.run_job(download)

        self.assertIsInstance(error, web.job_control.JobCancelled)
        self.assertEqual(left, [])
        restore.assert_not_called()

    def test_refuses_before_downloading_when_the_disk_is_too_full(self):
        download = Mock()
        restore, error, _left = self.run_job(download, free_bytes=1024)

        self.assertRegex(str(error), "Pas assez de place")
        download.assert_not_called()

    def test_action_refuses_a_backup_missing_from_the_current_list(self):
        with (
            patch("odoo_manager_web.validate_project", return_value="DEMO"),
            patch.dict(web.REMOTE_BACKUPS, {"backups": {}}),
            self.assertRaisesRegex(ValueError, "actualise la liste"),
        ):
            web.restore_remote_backup_action({"project": "DEMO", "db": "demo", "backup": "missing"})

    def test_listing_keeps_s3_keys_out_of_the_interface(self):
        backup = self.backup()
        with patch.dict(web.REMOTE_BACKUPS, {"password": "pwd", "backups": {backup.id: backup}}):
            payload = web.remote_backups_snapshot()

        self.assertTrue(payload["connected"])
        self.assertEqual(payload["backups"][0]["id"], backup.id)
        self.assertNotIn("SK", json.dumps(payload))
        self.assertNotIn("pwd", json.dumps(payload))


if __name__ == "__main__":
    unittest.main()


class ContainerFolderSizeTests(unittest.TestCase):
    """Sous Linux, les dossiers des conteneurs ne sont lisibles que depuis un conteneur."""

    def test_replaces_unreadable_folders_with_the_container_measure(self):
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary)
            (project / "postgresql_data").mkdir()
            (project / "odoo_data").mkdir()
            sizes = {str(project): 10_000, str(project / "postgresql_data"): 4096, str(project / "odoo_data"): 1000}
            measured = {"postgresql_data": 900_000, "odoo_data": None}

            replaced = web.measure_container_folders(
                project, sizes, "pgvector/pgvector:pg16", lambda path, _image: measured[path.name]
            )

            self.assertEqual(900_000, sizes[str(project / "postgresql_data")])
            self.assertEqual(1000, sizes[str(project / "odoo_data")])
            self.assertEqual(10_000 - 4096 + 900_000, sizes[str(project)])
            self.assertTrue(replaced)

    def test_reads_the_size_printed_by_du_in_the_container(self):
        with patch.object(web, "run_capture", return_value=(0, "123\t/measured\n")) as run:
            # Chemin Linux en texte : cette mesure ne sert que sous Linux, Path l'écrirait à la Windows.
            self.assertEqual(123 * 1024, web.container_directory_size("/w/demo/postgresql_data", "pg:16"))
        command = run.call_args.args[0]
        self.assertIn("/w/demo/postgresql_data:/measured:ro", command)
        self.assertEqual(["never"], command[command.index("--pull") + 1 : command.index("--pull") + 2])

    def test_no_size_when_docker_fails(self):
        with patch.object(web, "run_capture", return_value=(125, "Unable to find image")):
            self.assertIsNone(web.container_directory_size("/w/demo/postgresql_data", "pg:16"))

    def test_finds_the_postgres_image_of_the_project(self):
        compose = (
            "services:\n  db:\n    image: pgvector/pgvector:pg16\n  odoo:\n    image: sudokeys/docker-odoo-local:19.0\n"
        )
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "docker-compose.yml"
            path.write_text(compose, encoding="utf-8")
            self.assertEqual("pgvector/pgvector:pg16", web.postgres_image_of(Path(temporary)))

    def test_trash_entry_counts_its_database_measured_in_a_container(self):
        with tempfile.TemporaryDirectory() as temporary:
            trash = Path(temporary) / ".odoo_manager_deleted"
            project = trash / "20261113_120000_demo"
            (project / "postgresql_data").mkdir(parents=True)
            (project / "docker-compose.yml").write_text("services:\n  db:\n    image: postgres:16\n", encoding="utf-8")
            entry = {"name": project.name, "project": "demo", "deleted_at": "2026-11-13 12:00"}
            job = Mock()
            with (
                patch.object(web, "WORKSPACE", Path(temporary)),
                patch.object(web, "DELETED_PROJECTS", trash),
                patch.object(web, "project_dirs", return_value=[]),
                patch.object(web, "trash_entries", return_value=[entry]),
                patch.object(web, "MANAGER_FOLDERS", {}),
                patch.object(web, "docker_available", return_value=(False, "")),
                patch.object(web, "container_measurement_needed", return_value=True),
                patch.object(
                    web, "directory_sizes", return_value={str(project): 8192, str(project / "postgresql_data"): 4096}
                ),
                patch.object(web, "container_directory_size", return_value=500_000_000) as measure,
                patch.object(web, "apparent_directory_size") as apparent,
                patch.object(web, "publish_event"),
            ):
                web.scan_disk_usage_job(job)

            row = web.DISK_USAGE["report"]["trash"][0]
            measure.assert_called_once_with(project / "postgresql_data", "postgres:16")
            apparent.assert_not_called()
            self.assertEqual(
                (8192 - 4096 + 500_000_000, 8192 - 4096 + 500_000_000), (row["bytes"], row["apparent_bytes"])
            )


class RemoveTreeTests(unittest.TestCase):
    """Sous Linux, les données des bases appartiennent au compte du conteneur."""

    def test_container_empties_the_folder_before_sudo(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "20261113_120000_demo"
            path.mkdir()
            (path / "docker-compose.yml").write_text("services:\n  db:\n    image: postgres:16\n", encoding="utf-8")
            job = Mock()
            with (
                patch.object(web, "platform_id", return_value="linux"),
                patch.object(web.shutil, "rmtree", side_effect=[PermissionError(13, "denied"), None]),
                patch.object(web, "run_capture", return_value=(0, "")) as run,
                patch.object(web, "privileged_prefix") as sudo,
            ):
                web.remove_tree(job, path)

        command = run.call_args.args[0]
        self.assertIn(f"{path}:/removed", command)
        self.assertEqual(["postgres:16", "/removed", "-mindepth", "1", "-delete"], command[-5:])
        sudo.assert_not_called()

    def test_falls_back_to_sudo_when_docker_cannot(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "20261113_120000_demo"
            path.mkdir()
            (path / "docker-compose.yml").write_text("services:\n  db:\n    image: postgres:16\n", encoding="utf-8")
            with (
                patch.object(web, "platform_id", return_value="linux"),
                patch.object(web.shutil, "rmtree", side_effect=PermissionError(13, "denied")),
                patch.object(web, "run_capture", return_value=(125, "Unable to find image")),
                patch.object(web, "privileged_prefix", return_value=[]),
                self.assertRaisesRegex(RuntimeError, "Droits insuffisants"),
            ):
                web.remove_tree(Mock(), path)

    def test_never_used_outside_linux(self):
        with patch.object(web, "platform_id", return_value="macos"), patch.object(web, "run_capture") as run:
            self.assertFalse(web.remove_tree_in_container(Path("/w/demo")))
        run.assert_not_called()


class AnnexCloneRemovalTests(unittest.TestCase):
    """Clone d'un dépôt hors du projet : jamais effacé s'il porte du travail pas encore envoyé."""

    def remove(self, status, unsent):
        with tempfile.TemporaryDirectory() as temporary:
            worktree = Path(temporary) / "ti21763" / "securidom-addons"
            worktree.mkdir(parents=True)
            job = Mock()
            outputs = {"status": (0, status), "log": (0, unsent)}
            with patch.object(web, "checkout_git", side_effect=lambda _c, _r, verb, *_a: outputs[verb]):
                web.remove_annex_clone(job, Mock(), worktree, "TI21763")
            return worktree.exists(), job.add.call_args.args[0]

    def test_clean_clone_is_removed(self):
        exists, message = self.remove("", "")
        self.assertFalse(exists)
        self.assertIn("reste sur GitLab", message)

    def test_modified_or_unsent_clone_is_kept(self):
        self.assertTrue(self.remove(" M securidom_base/models.py\n", "")[0])
        self.assertTrue(self.remove("", "c1d3654 [IMP] french translations\n")[0])
