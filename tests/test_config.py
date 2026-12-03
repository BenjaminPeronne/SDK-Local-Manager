import tempfile
import unittest
from pathlib import Path
from unittest import mock

from odoo_manager_core.config import (
    DEFAULT_API_PORT,
    ManagerSettings,
    SettingsStore,
    default_config_dir,
    expand_home_reference,
    normalize_legacy_workspace,
)


class SettingsTests(unittest.TestCase):
    def test_home_reference_is_expanded_for_legacy_traefik_setting(self):
        self.assertEqual(
            expand_home_reference(r"$HOME\docker-local-tools\traefik", home="C:/Users/Demo"),
            str(Path("C:/Users/Demo") / "docker-local-tools" / "traefik"),
        )

    def test_platform_config_directories(self):
        home = Path("/home/test")
        self.assertEqual(
            default_config_dir("Darwin", {}, home),
            home / "Library" / "Application Support" / "Odoo Manager",
        )
        self.assertEqual(
            default_config_dir("Linux", {"XDG_CONFIG_HOME": "/config"}, home),
            Path("/config/odoo-manager"),
        )
        self.assertEqual(
            default_config_dir("Windows", {"APPDATA": "C:/Users/test/AppData/Roaming"}, home),
            Path("C:/Users/test/AppData/Roaming/Odoo Manager"),
        )

    @mock.patch("odoo_manager_core.config.platform.system", return_value="Linux")
    def test_store_round_trip_and_validation(self, _system):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            workspace = root / "workspace"
            config_file = root / "config.json"
            store = SettingsStore(workspace, config_file)
            settings = store.update(
                {
                    "workspace": str(workspace),
                    "execution_mode": "wsl",
                    "wsl_distribution": "Ubuntu",
                    "docker_poll_interval": 1,
                    "api_port": 19876,
                    "sticky_header": True,
                    "interface_icon": "local",
                    "interface_layout": "refined",
                    "seasonal_decorations": False,
                    "onboarding_completed": True,
                    "migration_banner_dismissed": True,
                    "beta_interface_banner_dismissed": True,
                },
                create_workspace=True,
            )
            loaded = store.load()
            self.assertEqual(settings, loaded)
            self.assertEqual(loaded.execution_mode, "wsl")
            self.assertEqual(loaded.docker_poll_interval, 3)
            self.assertEqual(loaded.api_port, 19876)
            self.assertTrue(loaded.sticky_header)
            self.assertEqual(loaded.interface_icon, "local")
            self.assertEqual(loaded.interface_layout, "refined")
            self.assertFalse(loaded.seasonal_decorations)
            self.assertTrue(loaded.onboarding_completed)
            # Le bandeau masqué doit survivre au redémarrage : c'est tout son intérêt.
            self.assertTrue(loaded.migration_banner_dismissed)
            # La proposition de l'interface affinée, fermée ou acceptée, ne revient pas.
            self.assertTrue(loaded.beta_interface_banner_dismissed)

    def test_obsolete_open_odoo_start_preference_is_ignored(self):
        settings = ManagerSettings.from_dict({"start_project_before_open": True}, "/tmp/workspace")
        self.assertNotIn("start_project_before_open", settings.to_dict())
        # Réglage « Affichage technique » retiré : un ancien fichier qui le contient se charge sans lui.
        self.assertNotIn(
            "show_technical_details",
            ManagerSettings.from_dict({"show_technical_details": True}, "/tmp/workspace").to_dict(),
        )
        self.assertFalse(settings.sticky_header)
        self.assertFalse(settings.migration_banner_dismissed)
        self.assertFalse(settings.beta_interface_banner_dismissed)

    def test_removed_page_layout_settings_are_ignored(self):
        settings = ManagerSettings.from_dict({"bases_layout": "compact", "modules_layout": "compact"}, "/tmp/workspace")

        self.assertNotIn("bases_layout", settings.to_dict())
        self.assertNotIn("modules_layout", settings.to_dict())

    def test_interface_icon_defaults_to_manager_for_unknown_value(self):
        settings = ManagerSettings.from_dict({"interface_icon": "unknown"}, "/tmp/workspace")

        self.assertEqual(settings.interface_icon, "manager")

    def test_interface_layout_defaults_to_refined_for_missing_or_unknown_value(self):
        self.assertEqual(ManagerSettings.from_dict({}, "/tmp/workspace").interface_layout, "refined")
        self.assertEqual(
            ManagerSettings.from_dict({"interface_layout": "unknown"}, "/tmp/workspace").interface_layout,
            "refined",
        )
        # Un choix explicite de l'interface classique est conservé.
        self.assertEqual(
            ManagerSettings.from_dict({"interface_layout": "classic"}, "/tmp/workspace").interface_layout,
            "classic",
        )
        self.assertEqual(
            ManagerSettings.from_dict({"interface_layout": "REFINED"}, "/tmp/workspace").interface_layout,
            "refined",
        )

    def test_fast_project_creation_is_optional_and_persisted(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = SettingsStore(root, config_file=root / "config.json")

            self.assertFalse(store.load().fast_project_creation)
            store.update({"fast_project_creation": True})
            self.assertTrue(store.load().fast_project_creation)
            store.update({"fast_project_creation": False})
            self.assertFalse(store.load().fast_project_creation)

    def test_seasonal_decorations_are_on_unless_turned_off(self):
        self.assertTrue(ManagerSettings.from_dict({}, "/tmp/workspace").seasonal_decorations)
        self.assertFalse(
            ManagerSettings.from_dict({"seasonal_decorations": False}, "/tmp/workspace").seasonal_decorations
        )

    def test_invalid_mode_uses_native(self):
        settings = ManagerSettings.from_dict({"execution_mode": "dos"}, "/tmp/workspace")
        self.assertEqual(settings.execution_mode, "native")

    def test_api_port_defaults_and_rejects_invalid_values(self):
        self.assertEqual(ManagerSettings.from_dict({}, "/tmp/workspace").api_port, DEFAULT_API_PORT)
        self.assertEqual(
            ManagerSettings.from_dict({"api_port": 80}, "/tmp/workspace").api_port,
            DEFAULT_API_PORT,
        )
        self.assertEqual(
            ManagerSettings.from_dict({"api_port": "invalid"}, "/tmp/workspace").api_port,
            DEFAULT_API_PORT,
        )

    def test_wsl_unc_workspace_is_preserved_in_canonical_form(self):
        settings = ManagerSettings.from_dict(
            {},
            r"\\wsl$\Ubuntu\home\demo\Odoo-projects",
        )

        self.assertEqual(
            settings.workspace,
            r"\\wsl.localhost\Ubuntu\home\demo\Odoo-projects",
        )

    @mock.patch("odoo_manager_core.config.platform.system", return_value="Windows")
    def test_windows_legacy_wsl_mode_is_migrated_to_automatic_native(self, _system):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            settings = SettingsStore(root / "workspace", root / "config.json").update(
                {"execution_mode": "wsl", "wsl_distribution": "Ubuntu"},
                create_workspace=True,
            )

        self.assertEqual(settings.execution_mode, "native")
        self.assertEqual(settings.wsl_distribution, "")


class AllowedOriginsSettingsTests(unittest.TestCase):
    """Autres adresses de l'interface ouverte dans un navigateur (route Traefik, par exemple)."""

    def test_origins_are_normalized_and_deduplicated_and_garbage_is_dropped(self):
        settings = ManagerSettings.from_dict(
            {
                "allowed_origins": [
                    "HTTP://Rika.localhost/",
                    "http://rika.localhost",
                    "https://sdk.localhost:8443",
                    "http://*.localhost",
                    "http://a.localhost/chemin",
                    "javascript:alert(1)",
                    "",
                ]
            },
            "/tmp/workspace",
        )
        self.assertEqual(settings.allowed_origins, ("http://rika.localhost", "https://sdk.localhost:8443"))

    def test_no_extra_origin_by_default_or_from_a_malformed_file(self):
        self.assertEqual(ManagerSettings.from_dict({}, "/tmp/workspace").allowed_origins, ())
        settings = ManagerSettings.from_dict({"allowed_origins": "http://rika.localhost"}, "/tmp/workspace")
        self.assertEqual(settings.allowed_origins, ())

    @mock.patch("odoo_manager_core.config.platform.system", return_value="Linux")
    def test_origins_survive_a_save(self, _system):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            store = SettingsStore(root / "workspace", root / "config.json")
            store.update({"allowed_origins": ["http://rika.localhost"]}, create_workspace=True)
            self.assertEqual(store.load().allowed_origins, ("http://rika.localhost",))


class LegacyWorkspaceTests(unittest.TestCase):
    """Dossier des anciens projets Windows, choisi à la main pour la migration."""

    def test_windows_path_is_read_through_the_linux_mount(self):
        self.assertEqual(normalize_legacy_workspace(r"D:\Projets\Odoo", "Linux"), "/mnt/d/Projets/Odoo")
        self.assertEqual(
            normalize_legacy_workspace("C:/Users/a/Odoo-projects/", "Linux"), "/mnt/c/Users/a/Odoo-projects"
        )
        self.assertEqual(normalize_legacy_workspace("E:\\", "Linux"), "/mnt/e")

    def test_other_values_are_kept(self):
        self.assertEqual(normalize_legacy_workspace(r"D:\Projets", "Windows"), r"D:\Projets")
        self.assertEqual(normalize_legacy_workspace("/mnt/d/Projets", "Linux"), "/mnt/d/Projets")
        self.assertEqual(normalize_legacy_workspace("  ", "Linux"), "")

    def test_a_chosen_folder_is_saved_and_can_be_reset(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "anciens").mkdir()
            store = SettingsStore(root / "workspace", root / "config.json")
            saved = store.update({"legacy_workspace": str(root / "anciens")}, create_workspace=True)
            self.assertEqual(saved.legacy_workspace, str(root / "anciens"))
            self.assertEqual(store.load().legacy_workspace, str(root / "anciens"))
            # Chaîne vide : retour à la détection automatique.
            self.assertEqual(store.update({"legacy_workspace": ""}).legacy_workspace, "")

    def test_a_missing_folder_is_refused_without_saving(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            store = SettingsStore(root / "workspace", root / "config.json")
            with self.assertRaisesRegex(ValueError, "introuvable"):
                store.update({"legacy_workspace": str(root / "absent")}, create_workspace=True)
            self.assertFalse((root / "config.json").exists())

    def test_an_unchanged_folder_that_disappeared_does_not_block_other_settings(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "anciens").mkdir()
            store = SettingsStore(root / "workspace", root / "config.json")
            store.update({"legacy_workspace": str(root / "anciens")}, create_workspace=True)
            (root / "anciens").rmdir()
            saved = store.update({"legacy_workspace": str(root / "anciens"), "sticky_header": True})
            self.assertTrue(saved.sticky_header)

    def test_the_linux_environment_itself_is_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            store = SettingsStore(root / "workspace", root / "config.json")
            with self.assertRaisesRegex(ValueError, "déjà dans l’environnement Linux"):
                store.update(
                    {"legacy_workspace": r"\\wsl.localhost\SDK-Manager\home\sdk\Odoo-projects"},
                    create_workspace=True,
                )


if __name__ == "__main__":
    unittest.main()
