import shlex
import unittest

from odoo_manager_core import ticket_annexes as annexes

MAIN_LABELS = {
    "traefik.enable": "true",
    "traefik.http.routers.odoo-demo.rule": "Host(`dev.demo.localhost`)",
    "traefik.http.routers.odoo-demo.service": "odoo-demo@docker",
    "traefik.http.routers.odoo-demo-ws.rule": "Path(`/websocket`) && Host(`dev.demo.localhost`)",
    "traefik.http.services.odoo-demo.loadbalancer.server.port": "8069",
    "com.docker.compose.project": "demo",
}


class TicketAnnexNamingTests(unittest.TestCase):
    def test_reference_follows_branch_naming_rule(self):
        self.assertEqual(annexes.normalize_ref(" TI1234 "), "ti1234")
        self.assertEqual(annexes.normalize_ref("t42"), "T42")
        for wrong in ("", "1234", "ticket12", "ti12a", "ti"):
            with self.assertRaises(ValueError):
                annexes.normalize_ref(wrong)

    def test_branch_adds_optional_kebab_subject(self):
        self.assertEqual(annexes.branch_name("ti12"), "ti12")
        self.assertEqual(annexes.branch_name("T12", "Remise-client"), "T12-remise-client")
        with self.assertRaises(ValueError):
            annexes.branch_name("T12", "remise client")

    def test_container_and_host_are_lowercase_and_scoped_to_project(self):
        self.assertEqual(annexes.annex_container("demo", "T42"), "odoo-demo-t42")
        self.assertEqual(annexes.annex_host("demo", "T42"), "t42.demo.localhost")


class TicketAnnexRunTests(unittest.TestCase):
    def test_run_reuses_main_container_with_annex_routes_and_worktree_first(self):
        main = {
            "image": "sudokeys/docker-odoo-local:19.0",
            "labels": MAIN_LABELS,
            "mounts": [
                {"type": "bind", "source": "/p/demo/odoo.conf", "destination": "/home/odoo/srv/conf/odoo.conf"},
                {"type": "volume", "source": "/var/lib/docker/volumes/x", "destination": "/home/odoo/srv"},
            ],
            "addons_path": ["/home/odoo/srv/server/addons", "/home/odoo/srv/server/odoo/addons"],
        }
        arguments = annexes.annex_run_arguments(
            "demo",
            "T42",
            "T42-remise",
            "demo_t42",
            "/p/demo/odoo/annexes/t42/repo",
            "./odoo/annexes/t42/repo",
            "/p/demo/odoo/addons-store/repo",
            main,
            "traefik-local",
            "f() ( : ); ",
        )
        self.assertEqual(arguments[arguments.index("--name") + 1], "odoo-demo-t42")
        self.assertIn("traefik.http.routers.odoo-demo-t42.rule=Host(`t42.demo.localhost`)", arguments)
        self.assertIn(
            "traefik.http.routers.odoo-demo-t42-ws.rule=Path(`/websocket`) && Host(`t42.demo.localhost`)", arguments
        )
        self.assertNotIn("com.docker.compose.project=demo", arguments)
        self.assertIn("/p/demo/odoo.conf:/home/odoo/srv/conf/odoo.conf", arguments)
        self.assertNotIn("/var/lib/docker/volumes/x:/home/odoo/srv", arguments)
        self.assertIn("./odoo/annexes/t42/repo:/mnt/annexe", arguments)
        self.assertIn("sdk.annex.worktree=/p/demo/odoo/annexes/t42/repo", arguments)
        self.assertEqual(arguments[-3:-1], ["sh", "-c"])
        script = shlex.split(arguments[-1].split("odoo_cli ", 1)[1])
        self.assertIn(
            "--addons-path=/mnt/annexe,/home/odoo/srv/server/addons,/home/odoo/srv/server/odoo/addons", script
        )
        self.assertEqual(annexes.command_database(arguments[-1]), "demo_t42")


class TicketAnnexDetectionTests(unittest.TestCase):
    def test_hand_made_and_managed_annexes_are_attached_to_their_project(self):
        containers = [
            {"name": "odoo-demo", "state": "running", "labels": MAIN_LABELS, "mounts": [], "command": ""},
            {
                "name": "odoo-t202604299-recette",
                "state": "running",
                "labels": {"traefik.http.routers.t202604299.rule": "Host(`t202604299.demo.localhost`)"},
                "mounts": [
                    {"source": "/p/livraison/addons", "destination": "/mnt/livraison"},
                    {"source": "/p/demo/odoo.conf", "destination": "/home/odoo/srv/conf/odoo.conf"},
                ],
                "command": "/home/odoo/srv/server/odoo/odoo-bin -c x --db-filter=^demo_test$ -u a,b",
            },
            {
                "name": "odoo-demo-ti7",
                "state": "exited",
                "labels": {
                    "traefik.http.routers.odoo-demo-ti7.rule": "Host(`ti7.demo.localhost`)",
                    annexes.ANNEX_PROJECT_LABEL: "demo",
                    annexes.ANNEX_REF_LABEL: "ti7",
                    annexes.ANNEX_BRANCH_LABEL: "ti7-stock",
                    annexes.ANNEX_DATABASE_LABEL: "demo_ti7",
                    annexes.ANNEX_WORKTREE_LABEL: "/p/demo/odoo/annexes/ti7/repo",
                },
                "mounts": [],
                "command": "",
            },
            {"name": "mailpit", "state": "running", "labels": {"x.rule": "Host(`mail.localhost`)"}},
            {"name": "other", "state": "running", "labels": {"x.rule": "Host(`t1.unknown.localhost`)"}},
        ]
        found = annexes.project_annexes(containers, ["demo"])
        self.assertEqual(list(found), ["demo"])
        hand, managed = found["demo"]
        self.assertEqual(
            (hand["ref"], hand["database"], hand["source"], hand["managed"]),
            ("t202604299", "demo_test", "/p/livraison/addons", False),
        )
        self.assertEqual(
            (managed["container"], managed["state"], managed["branch"], managed["database"], managed["managed"]),
            ("odoo-demo-ti7", "exited", "ti7-stock", "demo_ti7", True),
        )

    def test_database_read_from_short_or_long_option(self):
        self.assertEqual(annexes.command_database("odoo-bin -d base1 --db-filter=^x$"), "base1")
        self.assertEqual(annexes.command_database("odoo-bin --database=base2"), "base2")
        self.assertEqual(annexes.command_database("odoo-bin"), "")


class TicketBranchSearchTests(unittest.TestCase):
    def test_reference_finds_subject_branches_on_server_then_on_the_computer(self):
        output = "\n".join(
            [
                "ref: refs/heads/master\tHEAD",
                "a" * 40 + "\trefs/heads/master",
                "b" * 40 + "\trefs/heads/ti1234-remise-client",
                "c" * 40 + "\trefs/heads/ti12345",
                "d" * 40 + "\trefs/heads/TI1234",
            ]
        )
        self.assertEqual(
            annexes.ticket_branches(output, ["ti1234-remise-client", "ti1234-brouillon", "master"], "ti1234"),
            [
                {"branch": "TI1234", "remote": True},
                {"branch": "ti1234-brouillon", "remote": False},
                {"branch": "ti1234-remise-client", "remote": True},
            ],
        )

    def test_changed_modules_are_top_level_module_folders(self):
        paths = ["mod_a/models/x.py", "mod_a/views/y.xml", "README.md", "setup/mod_b/setup.py", "mod_c/__init__.py"]
        self.assertEqual(annexes.changed_modules(paths, lambda name: name in {"mod_a", "mod_c"}), ["mod_a", "mod_c"])


class TicketAnnexUpdatePassTests(unittest.TestCase):
    def test_update_pass_runs_once_without_name_labels_or_server(self):
        main = {"image": "img", "labels": MAIN_LABELS, "mounts": [], "addons_path": ["/a"]}
        arguments = annexes.annex_run_arguments(
            "demo", "T1", "T1", "demo_t1", "/w", "./w", "/r", main, "net", "", ["mod_a", "mod_b"], update_only=True
        )
        self.assertEqual(arguments[:2], ["run", "--rm"])
        self.assertNotIn("--name", arguments)
        self.assertNotIn("--label", arguments)
        self.assertIn("./w:/mnt/annexe", arguments)
        self.assertIn("-u mod_a,mod_b --stop-after-init --no-http", arguments[-1])
        server = annexes.annex_run_arguments(
            "demo", "T1", "T1", "demo_t1", "/w", "./w", "/r", main, "net", "", ["mod_a"]
        )
        self.assertIn("sdk.annex.modules=mod_a", server)
        self.assertNotIn("--stop-after-init", server[-1])


if __name__ == "__main__":
    unittest.main()
