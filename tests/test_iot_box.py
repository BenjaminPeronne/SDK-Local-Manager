import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import odoo_manager_web as web
from odoo_manager_core import iot_box


class IotBoxRecipeTests(unittest.TestCase):
    def test_unsupported_versions_are_explained(self):
        self.assertEqual(iot_box.unsupported_reason("18.0"), "")
        self.assertIn("16.0", iot_box.unsupported_reason("16.0"))
        self.assertIn("inconnue", iot_box.unsupported_reason(""))

    def test_token_goes_where_each_version_expects_it(self):
        self.assertIn("'iot.iot_token'", iot_box.store_token_sql("19.0", "abc"))
        self.assertIn("'iot_token'", iot_box.store_token_sql("17.0", "abc"))
        v20 = iot_box.store_token_sql("20.0", "abc")
        self.assertTrue(v20.startswith("insert into iot_box"))
        self.assertIn("'abc'", v20)

    def test_build_context_keeps_unix_line_endings(self):
        with tempfile.TemporaryDirectory() as directory:
            context = iot_box.write_build_context(Path(directory) / "build")
            self.assertEqual(sorted(p.name for p in context.iterdir()), sorted(iot_box.BUILD_FILES))
            self.assertNotIn(b"\r\n", (context / "entrypoint.sh").read_bytes())

    def test_box_runs_project_code_read_only_with_a_volume_per_version(self):
        arguments = iot_box.run_arguments("demo", "19.0", "traefik-local", "192.168.1", True)
        self.assertIn("./odoo/odoo:/home/pi/odoo:ro", arguments)
        self.assertIn("odoo-manager-iotbox-19.0:/home/pi", arguments)
        self.assertIn("IOTBOX_MODULES=iot_drivers,web", arguments)
        self.assertIn("IOTBOX_LAN=192.168.1", arguments)
        self.assertIn("9000:9000", arguments)
        self.assertEqual(arguments[-1], "odoo-manager-iotbox:19.0")
        self.assertNotIn("--publish", iot_box.run_arguments("demo", "19.0", "traefik-local", "192.168.1", False))


class IotBoxZebraTests(unittest.TestCase):
    def setUp(self):
        backend = {"__name__": "socket_backend"}
        exec(iot_box.SOCKET_BACKEND, backend)
        self.zpl_from_raster = backend["zpl_from_raster"]

    def test_receipt_raster_becomes_zpl_with_all_its_slices(self):
        first = b"\x1d\x76\x30\x00" + (2).to_bytes(2, "little") + (1).to_bytes(2, "little") + b"\xff\x00"
        second = b"\x1d\x76\x30\x00" + (2).to_bytes(2, "little") + (1).to_bytes(2, "little") + b"\x0f\xf0"
        cut = b"\x1d\x56\x41\x0a"
        self.assertEqual(self.zpl_from_raster(first + second + cut), b"^XA^PW16^LL2^FO0,0^GFA,4,4,2,FF000FF0^FS^XZ")

    def test_real_zpl_goes_through_untouched(self):
        self.assertEqual(self.zpl_from_raster(b"^XA^FDBonjour^FS^XZ"), b"^XA^FDBonjour^FS^XZ")


class IotBoxLanScanTests(unittest.TestCase):
    def test_print_port_is_only_tried_when_the_others_are_closed(self):
        scan = {"__name__": "lan_scan"}
        with patch.dict("os.environ", {"IOTBOX_LAN": ""}):
            exec(iot_box.LAN_SCAN, scan)
        tried = []
        scan["answers"] = lambda address: tried.append(address[1]) or address[1] == 631
        self.assertTrue(scan["is_printer"]("192.168.1.41"))
        self.assertEqual(tried, [631])

    def test_scan_slows_down_after_the_first_minutes(self):
        scan = {"__name__": "lan_scan"}
        with patch.dict("os.environ", {"IOTBOX_LAN": ""}):
            exec(iot_box.LAN_SCAN, scan)
        self.assertEqual([scan["pause"](passes) for passes in (1, 4, 5, 50)], [60, 60, 600, 600])


class IotBoxPairingTests(unittest.TestCase):
    def test_box_python_files_compile(self):
        compile(iot_box.SITECUSTOMIZE, "sitecustomize.py", "exec")
        compile(iot_box.LAN_SCAN, "lan_scan.py", "exec")

    def test_box_keeps_the_docker_server_when_the_base_sends_its_localhost_url(self):
        check = (
            "import configparser\n"
            "conf = configparser.RawConfigParser()\n"
            "conf.add_section('iot.box')\n"
            "conf.set('iot.box', 'remote_server', 'http://odoo-demo:8069')\n"
            "conf.set('iot.box', 'remote_server', 'http://dev.demo.localhost')\n"
            "print(conf.get('iot.box', 'remote_server'))\n"
        )
        # Le patch change Python pour tout le processus : il tourne à part.
        result = subprocess.run(
            [sys.executable, "-I", "-c", iot_box.SITECUSTOMIZE + "\n" + check],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(result.stdout.strip(), "http://odoo-demo:8069")

    def test_pairing_token_targets_the_project_container_and_database(self):
        token = iot_box.pairing_token("demo", "base a", "abc", "uuid", "")
        self.assertEqual(token, "http://odoo-demo:8069?token=abc&db_uuid=uuid&enterprise_code=&db_name=base+a")

    def test_box_identifiers_keep_only_the_mac_and_serial(self):
        identifiers = iot_box.box_identifiers("map[net:{BE:84:2D:5C:F8:59 x'}]", "SDKba5fd6001833\n'; drop")
        self.assertEqual(identifiers, "'SDKba5fd6001833', 'be:84:2d:5c:f8:59'")
        self.assertEqual(iot_box.box_identifiers("", ""), "''")

    def test_connect_failure_reads_the_box_answer(self):
        self.assertEqual(iot_box.connect_failure('{"result": {"status": "success"}}'), "")
        self.assertEqual(iot_box.connect_failure('{"result": {"status": "failure", "message": "Non"}}'), "Non")
        self.assertIn("répondu", iot_box.connect_failure("<html>"))


class IotBoxConnectTests(unittest.TestCase):
    def setUp(self):
        self.lines = []
        self.job = type("Job", (), {"add": lambda _job, line: self.lines.append(line)})()
        patcher = patch.object(web.time, "sleep")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_box_that_stops_is_reported_at_once_with_its_journal(self):
        with (
            patch.object(web, "container_status", return_value="exited"),
            patch.object(web, "run_capture", return_value=(0, "cp: permission denied")) as run_capture,
        ):
            with self.assertRaisesRegex(RuntimeError, "s'est arrêtée"):
                web.connect_iotbox(self.job, "19.0", "jeton")
        self.assertEqual(run_capture.call_count, 1)
        self.assertIn("cp: permission denied", self.lines)

    def test_a_slow_box_is_waited_for(self):
        answers = [(7, "connexion refusée"), (7, "connexion refusée"), (0, '{"result": {"status": "success"}}')]
        with (
            patch.object(web, "container_status", return_value="running"),
            patch.object(web, "run_capture", side_effect=answers),
        ):
            web.connect_iotbox(self.job, "19.0", "jeton")

    def test_giving_up_shows_the_real_error(self):
        with (
            patch.object(web, "IOTBOX_START_SECONDS", 0.001),
            patch.object(web, "container_status", return_value="running"),
            patch.object(web, "run_capture", return_value=(7, "wsl: erreur précise")),
        ):
            with self.assertRaisesRegex(RuntimeError, "après 5 minutes"):
                web.connect_iotbox(self.job, "19.0", "jeton")


class IotBoxJobTests(unittest.TestCase):
    def test_link_needs_the_project_started(self):
        with (
            patch.object(web, "validate_project", side_effect=lambda project: project),
            patch.object(web, "project_odoo_version", return_value="19.0"),
            patch.object(web, "container_status", return_value="exited"),
            patch.object(web, "psql_capture") as psql_capture,
        ):
            with self.assertRaisesRegex(RuntimeError, "Démarre d'abord demo"):
                web.link_iotbox_job(object(), "demo", "base")
        psql_capture.assert_not_called()

    def test_start_refuses_a_project_on_an_unsupported_version(self):
        with (
            patch.object(web, "validate_project", side_effect=lambda project: project),
            patch.object(web, "project_odoo_version", return_value="16.0"),
            patch.object(web, "run_stream") as run_stream,
        ):
            with self.assertRaisesRegex(RuntimeError, "17.0, 18.0, 19.0, 20.0"):
                web.start_iotbox_job(object(), "demo")
        run_stream.assert_not_called()

    def test_terminal_port_stays_with_the_box_that_publishes_it(self):
        recipe = iot_box.box_recipe("192.168.1", True)
        with (
            patch.object(web, "iotbox_owner", return_value=("demo", "19.0", recipe)),
            patch.object(web, "host_port_in_use", return_value=True),
        ):
            self.assertTrue(web.iotbox_network("running")[1])

    def test_terminal_port_busy_elsewhere_is_left_out_then_taken_back(self):
        with (
            patch.object(web, "iotbox_owner", return_value=("demo", "19.0", iot_box.box_recipe("192.168.1", False))),
            patch.object(web, "host_port_in_use", side_effect=[True, False]),
        ):
            self.assertFalse(web.iotbox_network("running")[1])
            self.assertTrue(web.iotbox_network("running")[1])

    def test_status_reads_the_box_owner_once(self):
        web.IOTBOX_OWNER = None
        docker = {"running": True}
        traefik = {"running": True, "http_port": 80}
        with (
            patch.object(web, "container_status", return_value="running"),
            patch.object(web, "run_capture", return_value=(0, "demo|19.0|abc\n")) as run_capture,
        ):
            first = web.iotbox_status(docker, traefik)
            web.iotbox_status(docker, traefik)
        self.assertEqual((first["project"], first["version"]), ("demo", "19.0"))
        self.assertEqual(run_capture.call_count, 1)
        with patch.object(web, "container_status", return_value="absent"):
            self.assertEqual(web.iotbox_status(docker, traefik)["project"], "")
        self.assertIsNone(web.IOTBOX_OWNER)


if __name__ == "__main__":
    unittest.main()
