import io
import stat
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock
from unittest.mock import ANY

import odoo_manager_web as web
from odoo_manager_core.config import ManagerSettings
from tests import test_git_checkouts


class DummyJob:
    def __init__(self):
        self.lines = []

    def add(self, line):
        self.lines.append(line)


class ModuleLayoutTests(unittest.TestCase):
    def test_listing_reads_authors_of_modules_not_registered_in_a_database(self):
        (self.external / "__manifest__.py").write_text(
            "{'name': 'Custom', 'author': 'Sudokeys, OCA'}\n", encoding="utf-8"
        )
        web.link_module_candidates(DummyJob(), self.project, [self.external])

        modules = web.modules_for(self.project)

        self.assertEqual(
            "Sudokeys, OCA", next(module for module in modules if module["name"] == "custom_module")["author"]
        )

    def test_listing_reads_wsl_authors_from_the_batched_manifest_graph(self):
        web.link_module_candidates(DummyJob(), self.project, [self.external])
        path = self.project_root / "odoo" / "addons" / "custom_module"
        metadata = {"removable": True, "removal_mode": "link_and_storage", "removal_note": ""}
        with (
            mock.patch.dict(web.WSL_MODULE_METADATA, {str(path).casefold(): metadata}),
            mock.patch.object(web, "wsl_module_graph", return_value={"custom_module": {"author": "Sudokeys"}}) as graph,
            mock.patch.object(
                web, "module_location_info", return_value={"path": str(path), "source_path": str(self.external)}
            ),
        ):
            modules = web.modules_for(self.project)
        self.assertEqual("Sudokeys", modules[0]["author"])
        graph.assert_called_once_with(self.project)

    def test_cached_listing_rechecks_link_safety_without_rebuilding_layout_per_module(self):
        web.link_module_candidates(DummyJob(), self.project, [self.external])
        with mock.patch.object(web, "module_layout_context", wraps=web.module_layout_context) as layout:
            first = web.modules_for(self.project)
            self.assertEqual(1, layout.call_count)
        self.assertEqual("link_and_storage", first[0]["removal_mode"])
        link = self.project_root / "odoo" / "addons" / "custom_module"
        link.unlink()
        link.symlink_to(self.external)
        with mock.patch.object(web, "module_layout_context", wraps=web.module_layout_context) as layout:
            second = web.modules_for(self.project)
            self.assertEqual(1, layout.call_count)
        self.assertEqual("link_only", second[0]["removal_mode"])

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.project = "TEST_PROJECT"
        self.project_root = self.root / self.project
        (self.project_root / "odoo" / "addons").mkdir(parents=True)
        (self.project_root / "odoo" / "addons-store").mkdir(parents=True)
        (self.project_root / "odoo" / "odoo" / "addons").mkdir(parents=True)
        (self.project_root / "compose.yml").write_text("services: {}\n", encoding="utf-8")
        self.external = self.root / "external" / "custom_module"
        self.external.mkdir(parents=True)
        (self.external / "__manifest__.py").write_text("{'name': 'Custom'}\n", encoding="utf-8")

        self.previous_workspace = web.WORKSPACE
        self.previous_deleted_modules = web.DELETED_MODULES
        web.WORKSPACE = self.root
        web.DELETED_MODULES = self.root / ".deleted_modules"
        web.clear_project_module_cache(self.project)

    def tearDown(self):
        web.WORKSPACE = self.previous_workspace
        web.DELETED_MODULES = self.previous_deleted_modules
        web.clear_project_module_cache(self.project)
        self.temporary.cleanup()

    def test_link_module_copies_to_storage_and_creates_relative_link(self):
        job = DummyJob()

        web.link_module_candidates(job, self.project, [self.external])

        storage = self.project_root / "odoo" / "addons-store" / "custom_module"
        link = self.project_root / "odoo" / "addons" / "custom_module"

        self.assertTrue(storage.is_dir())
        self.assertTrue(link.is_symlink())
        self.assertEqual(Path("../addons-store/custom_module"), Path(link.readlink()))

        modules = web.modules_for(self.project)
        module = next(item for item in modules if item["name"] == "custom_module")
        self.assertEqual(str(link), module["path"])
        self.assertEqual(str(link), module["link_path"])
        self.assertEqual(str(storage.resolve(strict=False)), module["source_path"])
        self.assertEqual("lien vers addons-store", module["path_kind"])

    def test_modules_report_odoo_enterprise_and_other_origins(self):
        community = self.project_root / "odoo" / "odoo" / "addons" / "community_module"
        base = self.project_root / "odoo" / "odoo" / "odoo" / "addons" / "base_module"
        enterprise = self.project_root / "odoo" / "addons-store" / "odoo_enterprise" / "enterprise_module"
        for module in (community, base, enterprise):
            module.mkdir(parents=True)
            (module / "__manifest__.py").write_text("{'name': 'Test'}\n", encoding="utf-8")

        web.link_module_candidates(DummyJob(), self.project, [self.external])

        origins = {module["name"]: module["origin"] for module in web.modules_for(self.project)}

        self.assertEqual("odoo", origins["community_module"])
        self.assertEqual("odoo", origins["base_module"])
        self.assertEqual("enterprise", origins["enterprise_module"])
        self.assertEqual("other", origins["custom_module"])

    @mock.patch("odoo_manager_web.platform_id", return_value="windows")
    @mock.patch("odoo_manager_web.run_capture")
    def test_wsl_workspace_scans_relative_addon_links_inside_linux(self, run_capture, _platform):
        workspace = r"\\wsl.localhost\Ubuntu\home\demo\Odoo-projects"
        run_capture.return_value = (
            0,
            "/home/demo/Odoo-projects/TEST_PROJECT/odoo/addons/custom_module\t"
            "/home/demo/Odoo-projects/TEST_PROJECT/odoo/addons-store/custom_module\t1",
        )
        previous_settings = web.SETTINGS
        try:
            web.SETTINGS = ManagerSettings.from_dict({}, workspace)
            web.WORKSPACE = Path(workspace)
            web.WSL_MODULE_METADATA.clear()

            modules = web.modules_for(self.project)
        finally:
            web.SETTINGS = previous_settings
            web.WORKSPACE = self.root
            web.clear_project_module_cache(self.project)

        self.assertEqual([module["name"] for module in modules], ["custom_module"])
        self.assertEqual(modules[0]["path_kind"], "lien vers addons-store")
        self.assertEqual(modules[0]["removal_mode"], "link_and_storage")
        command = run_capture.call_args.args[0]
        self.assertEqual(command[:5], ["wsl.exe", "-d", "Ubuntu", "--exec", "sh"])

    @mock.patch("odoo_manager_web.platform_id", return_value="windows")
    @mock.patch("odoo_manager_web.run_capture", return_value=(3, "Aucun dossier addons lisible depuis WSL."))
    def test_wsl_module_scan_failure_is_reported_instead_of_returning_empty(self, _run_capture, _platform):
        workspace = r"\\wsl.localhost\Ubuntu\home\demo\Odoo-projects"
        previous_settings = web.SETTINGS
        try:
            web.SETTINGS = ManagerSettings.from_dict({}, workspace)
            web.WORKSPACE = Path(workspace)
            web.clear_project_module_cache(self.project)

            with self.assertRaisesRegex(RuntimeError, "Impossible de lire les modules.*WSL"):
                web.modules_for(self.project)
        finally:
            web.SETTINGS = previous_settings
            web.WORKSPACE = self.root
            web.clear_project_module_cache(self.project)

    # Liens WSL hérités d'une ancienne version : Windows ne peut pas les lire.
    @mock.patch("odoo_manager_web.contains_wsl_symlink", return_value=True)
    @mock.patch("odoo_manager_web.platform_id", return_value="windows")
    @mock.patch("odoo_manager_web.wsl_executable_available", return_value=True)
    @mock.patch("odoo_manager_web.wsl_execution_path")
    @mock.patch("odoo_manager_web.run_capture")
    def test_native_windows_workspace_resolves_wsl_links_inside_wsl(
        self, run_capture, execution_path, _wsl_available, _platform, _legacy_wsl_links
    ):
        linux_root = "/mnt/c/Users/demo/Odoo-projects/TEST_PROJECT"

        def translate(path, _distribution=""):
            text = str(path).replace("\\", "/")
            marker = "/TEST_PROJECT"
            suffix = text.split(marker, 1)[1] if marker in text else ""
            return linux_root + suffix

        execution_path.side_effect = translate
        run_capture.return_value = (
            0,
            f"{linux_root}/odoo/addons/account_3way_match\t{linux_root}/odoo/addons-store/account_3way_match\t1",
        )
        # Un résultat négatif mis en cache par un test précédent ne doit pas masquer WSL.
        web.WSL_SHELL_AVAILABILITY.clear()

        modules = web.modules_for(self.project)
        script = run_capture.call_args.args[0][run_capture.call_args.args[0].index("-c") + 1]
        self.assertNotIn("wslpath", script)

        self.assertEqual([module["name"] for module in modules], ["account_3way_match"])
        self.assertEqual(modules[0]["path_kind"], "lien vers addons-store")
        self.assertEqual(modules[0]["removal_mode"], "link_and_storage")
        self.assertEqual(
            modules[0]["source_path"],
            r"C:\Users\demo\Odoo-projects\TEST_PROJECT\odoo\addons-store\account_3way_match",
        )
        command = run_capture.call_args.args[0]
        self.assertEqual(command[:2], ["wsl.exe", "--exec"])

    def test_folder_copies_made_by_the_file_manager_are_not_listed_as_modules(self):
        # sudokeys_v19 : « sudokeys_project_tracking 2 », copie du Finder qu'Odoo ignore.
        store = self.project_root / "odoo" / "addons-store"
        for name in ("sudokeys_project_tracking", "sudokeys_project_tracking 2", "sale - Copie", "sale (1)"):
            (store / name).mkdir()
            (store / name / "__manifest__.py").write_text("{}\n", encoding="utf-8")

        self.assertEqual(["sudokeys_project_tracking"], [path.name for path in web.module_dirs(self.project)])

    def make_module(self, directory):
        directory.mkdir(parents=True)
        (directory / "__manifest__.py").write_text("{}\n", encoding="utf-8")
        return directory

    def test_modules_are_grouped_by_the_repository_they_come_from(self):
        store = self.project_root / "odoo" / "addons-store"
        addons = self.project_root / "odoo" / "addons"
        sha = "4ca6a5538a9624338ca51749011bf2e208458644"
        test_git_checkouts.make_git_checkout(
            store / "sodial-addons",
            "ref: refs/heads/dev",
            config='[remote "origin"]\n\turl = ssh://git@gitlab.sudokeys.com:10022/sudokeys/sodial-addons.git\n',
        )
        self.make_module(store / "sodial-addons" / "sodial_base")
        (addons / "sodial_base").symlink_to(Path("../addons-store/sodial-addons/sodial_base"))
        # Copie dans addons-store d'un module que le dépôt contient aussi : c'est elle qu'Odoo charge.
        self.make_module(store / "sodial-addons" / "sodial_sale")
        self.make_module(store / "sodial_sale")
        self.make_module(self.project_root / "odoo" / "odoo" / "addons" / "sale")
        self.make_module(store / "web_widget")
        web.record_imported_sources(
            self.project, ["web_widget"], "ssh://git@gitlab.sudokeys.com:10022/OCA/web.git", "17.0", sha
        )
        self.make_module(store / "lonely_copy")
        # Le dossier odoo/ peut être le dépôt de production du client : il ne compte jamais.
        test_git_checkouts.make_git_checkout(self.project_root / "odoo", "ref: refs/heads/preprod1")

        modules = web.modules_for(self.project)
        repositories = web.module_repositories(self.project, modules)

        by_module = {module["name"]: module["repository"] for module in modules}
        # Le dossier temporaire passe par un lien sous macOS (/var -> /private/var) : un seul groupe malgré tout.
        repository = str((store / "sodial-addons").resolve())
        self.assertEqual(repository, by_module["sodial_base"])
        self.assertEqual(repository, by_module["sodial_sale"])
        self.assertEqual("odoo", by_module["sale"])
        self.assertEqual("import:ssh://git@gitlab.sudokeys.com:10022/OCA/web.git#17.0", by_module["web_widget"])
        self.assertEqual("", by_module["lonely_copy"])
        self.assertEqual(
            [("sodial-addons", "git", "dev", False), ("web", "import", "17.0", False), ("odoo", "odoo", ANY, True)],
            [(item["name"], item["source"], item["branch"], item["standard"]) for item in repositories],
        )
        self.assertEqual("gitlab.sudokeys.com/OCA/web", repositories[1]["remote_label"])
        self.assertEqual(sha, repositories[1]["commit"])

    def test_imported_module_origin_is_forgotten_when_replaced_or_deleted(self):
        web.record_imported_sources(self.project, ["a", "b"], "git@example.invalid:x/y.git", "main")

        web.forget_imported_sources(self.project, ["a"])

        self.assertEqual(["b"], sorted(web.read_imported_sources(self.project)))
        web.imported_sources_path(self.project).write_text("pas du JSON", encoding="utf-8")
        self.assertEqual({}, web.read_imported_sources(self.project))

    @mock.patch("odoo_manager_web.module_dirs", return_value=iter(()))
    def test_empty_module_scan_is_not_cached(self, module_dirs):
        self.assertEqual(web.modules_for(self.project), [])
        module_dirs.return_value = iter(())
        self.assertEqual(web.modules_for(self.project), [])

        self.assertEqual(module_dirs.call_count, 2)

    def test_delete_module_removes_link_and_storage_copy(self):
        job = DummyJob()
        web.link_module_candidates(job, self.project, [self.external])

        removed = web.delete_module_file_entry(job, self.project, "custom_module")

        storage = self.project_root / "odoo" / "addons-store" / "custom_module"
        link = self.project_root / "odoo" / "addons" / "custom_module"

        self.assertTrue(removed)
        self.assertFalse(link.exists() or link.is_symlink())
        self.assertFalse(storage.exists())
        self.assertTrue(any((web.DELETED_MODULES / self.project).iterdir()))

    def test_normalize_legacy_source_link_migrates_to_addons_store(self):
        job = DummyJob()
        legacy = self.project_root / "odoo" / "odoo" / "addons" / "legacy_module"
        legacy.mkdir(parents=True)
        (legacy / "__manifest__.py").write_text("{'name': 'Legacy'}\n", encoding="utf-8")
        link = self.project_root / "odoo" / "addons" / "legacy_module"
        link.symlink_to(Path("../odoo/addons/legacy_module"), target_is_directory=True)

        web.normalize_module_layout_for_action(job, self.project, ["legacy_module"])

        storage = self.project_root / "odoo" / "addons-store" / "legacy_module"
        self.assertTrue(storage.is_dir())
        self.assertTrue(link.is_symlink())
        self.assertEqual(Path("../addons-store/legacy_module"), Path(link.readlink()))

    @mock.patch("odoo_manager_web.platform_id", return_value="windows")
    @mock.patch("odoo_manager_web.wsl_addon_link_targets")
    def test_normalize_leaves_wsl_links_unreadable_from_windows_untouched(self, link_targets, _platform):
        addons = self.project_root / "odoo" / "addons"
        storage = (self.project_root / "odoo" / "addons-store").resolve()
        link_targets.return_value = {
            "account_accountant": storage / "odoo_entreprise" / "account_accountant",
            "foreign_module": self.external,
        }
        real_exists = Path.exists

        def exists(path, *args, **kwargs):
            if path.parent == addons:
                raise OSError(1920, "Le système ne peut pas accéder au fichier")
            return real_exists(path, *args, **kwargs)

        job = DummyJob()
        with mock.patch.object(Path, "exists", autospec=True, side_effect=exists):
            web.normalize_module_layout_for_action(job, self.project, ["account_accountant", "foreign_module"])

        link_targets.assert_called_once_with(self.project, ["account_accountant", "foreign_module"])
        self.assertEqual(
            job.lines,
            ["Layout non normalisé pour foreign_module: entrée illisible depuis Windows, laissée inchangée."],
        )

    def test_nested_addons_store_repository_link_is_protected_from_delete(self):
        job = DummyJob()
        repository_module = self.project_root / "odoo" / "addons-store" / "sodial-addons" / "repo_module"
        repository_module.mkdir(parents=True)
        (repository_module / "__manifest__.py").write_text("{'name': 'Repo'}\n", encoding="utf-8")
        link = self.project_root / "odoo" / "addons" / "repo_module"
        link.symlink_to(Path("../addons-store/sodial-addons/repo_module"), target_is_directory=True)

        with self.assertRaises(RuntimeError):
            web.delete_module_file_entry(job, self.project, "repo_module")

    def test_replace_nested_addons_store_link_points_to_managed_copy(self):
        job = DummyJob()
        repository_module = self.project_root / "odoo" / "addons-store" / "sodial-addons" / "repo_module"
        repository_module.mkdir(parents=True)
        (repository_module / "__manifest__.py").write_text("{'name': 'Repo'}\n", encoding="utf-8")
        link = self.project_root / "odoo" / "addons" / "repo_module"
        link.symlink_to(Path("../addons-store/sodial-addons/repo_module"), target_is_directory=True)

        replacement = self.root / "replacement" / "repo_module"
        replacement.mkdir(parents=True)
        (replacement / "__manifest__.py").write_text("{'name': 'Replacement'}\n", encoding="utf-8")

        web.link_module_candidates(job, self.project, [replacement], replace_existing=True)

        storage = self.project_root / "odoo" / "addons-store" / "repo_module"
        self.assertTrue(repository_module.is_dir())
        self.assertTrue(storage.is_dir())
        self.assertTrue(link.is_symlink())
        self.assertEqual(Path("../addons-store/repo_module"), Path(link.readlink()))
        self.assertTrue(any("La source du dépôt est conservée" in line for line in job.lines))

    def test_replace_existing_managed_copy_when_link_still_targets_repository(self):
        job = DummyJob()
        repository_module = self.project_root / "odoo" / "addons-store" / "browseinfo" / "repo_module"
        repository_module.mkdir(parents=True)
        (repository_module / "__manifest__.py").write_text("{'name': 'Repository'}\n", encoding="utf-8")

        storage = self.project_root / "odoo" / "addons-store" / "repo_module"
        storage.mkdir()
        (storage / "__manifest__.py").write_text("{'name': 'Old managed copy'}\n", encoding="utf-8")

        link = self.project_root / "odoo" / "addons" / "repo_module"
        link.symlink_to(Path("../addons-store/browseinfo/repo_module"), target_is_directory=True)

        replacement = self.root / "replacement" / "repo_module"
        replacement.mkdir(parents=True)
        (replacement / "__manifest__.py").write_text("{'name': 'Fresh ZIP copy'}\n", encoding="utf-8")

        web.link_module_candidates(job, self.project, [replacement], replace_existing=True)

        self.assertTrue(repository_module.is_dir())
        self.assertIn("Fresh ZIP copy", (storage / "__manifest__.py").read_text(encoding="utf-8"))
        self.assertTrue(link.is_symlink())
        self.assertEqual(Path("../addons-store/repo_module"), Path(link.readlink()))

    def test_failed_zip_import_cleans_staging_directory(self):
        job = DummyJob()
        web.link_module_candidates(job, self.project, [self.external])

        archive_buffer = io.BytesIO()
        with zipfile.ZipFile(archive_buffer, "w") as archive:
            archive.writestr("custom_module/__manifest__.py", "{'name': 'Replacement'}\n")

        with self.assertRaises(RuntimeError):
            web.import_zip_modules_job(
                job,
                self.project,
                "custom_modules.zip",
                archive_buffer.getvalue(),
                replace_existing=False,
            )

        staging_root = web.project_staging_imports_root(self.project)
        self.assertFalse(any(staging_root.iterdir()))
        self.assertTrue(any("Archive temporaire nettoyée" in line for line in job.lines))

    def test_zip_import_ignores_packaging_symlinks_and_imports_real_modules(self):
        job = DummyJob()
        archive_buffer = io.BytesIO()
        with zipfile.ZipFile(archive_buffer, "w") as archive:
            archive.writestr(
                "stock-addons/available_stock_by_warehouse/__manifest__.py",
                "{'name': 'Available stock'}\n",
            )
            archive.writestr(
                "stock-addons/catalog_main_menu/__manifest__.py",
                "{'name': 'Catalog'}\n",
            )
            link = zipfile.ZipInfo(
                "stock-addons/setup/available_stock_by_warehouse/odoo/addons/available_stock_by_warehouse"
            )
            link.create_system = 3
            link.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(link, "../../../../available_stock_by_warehouse")

        inspection = web.inspect_zip_modules(
            self.project,
            "stock-addons.zip",
            archive_buffer.getvalue(),
        )
        self.assertEqual(
            ["available_stock_by_warehouse", "catalog_main_menu"],
            inspection["modules"],
        )
        self.assertEqual(1, inspection["ignored_symlinks"])

        web.import_zip_modules_job(
            job,
            self.project,
            "stock-addons.zip",
            archive_buffer.getvalue(),
            selected_modules="available_stock_by_warehouse",
        )

        storage = self.project_root / "odoo" / "addons-store" / "available_stock_by_warehouse"
        managed_link = self.project_root / "odoo" / "addons" / "available_stock_by_warehouse"
        self.assertTrue(storage.is_dir())
        self.assertTrue(managed_link.is_symlink())
        self.assertEqual(Path("../addons-store/available_stock_by_warehouse"), managed_link.readlink())
        self.assertFalse((self.project_root / "odoo" / "addons-store" / "catalog_main_menu").exists())
        self.assertFalse((self.project_root / "odoo" / "addons" / "catalog_main_menu").exists())
        self.assertTrue(any("Liens symboliques internes ignores" in line for line in job.lines))
        self.assertTrue(any("Modules sélectionnés pour l'import: 1" in line for line in job.lines))

    def test_zip_import_refuses_module_made_for_another_odoo_version(self):
        archive_buffer = io.BytesIO()
        with zipfile.ZipFile(archive_buffer, "w") as archive:
            archive.writestr("tracking/__manifest__.py", "{'name': 'Tracking', 'version': '19.0.1.11.0'}\n")
            archive.writestr("helper/__manifest__.py", "{'name': 'Helper', 'version': '17.0.1.0.0'}\n")

        with mock.patch.object(web, "project_odoo_version", return_value="17.0"):
            inspection = web.inspect_zip_modules(self.project, "modules.zip", archive_buffer.getvalue())
            self.assertEqual({"tracking": "19.0"}, inspection["incompatible"])
            self.assertEqual("17.0", inspection["odoo_version"])

            job = DummyJob()
            with self.assertRaisesRegex(RuntimeError, "tracking : prévu pour Odoo 19.0"):
                web.import_zip_modules_job(job, self.project, "modules.zip", archive_buffer.getvalue())

        # Tout ou rien : le module compatible n'est pas importé non plus.
        for name in ("tracking", "helper"):
            self.assertFalse((self.project_root / "odoo" / "addons-store" / name).exists())
            self.assertFalse((self.project_root / "odoo" / "addons" / name).is_symlink())

    def test_safe_extract_zip_rejects_path_traversal(self):
        archive_buffer = io.BytesIO()
        with zipfile.ZipFile(archive_buffer, "w") as archive:
            archive.writestr("../outside.txt", "unsafe")

        archive_path = self.root / "unsafe.zip"
        archive_path.write_bytes(archive_buffer.getvalue())
        destination = self.root / "extract"

        with self.assertRaisesRegex(RuntimeError, "Chemin ZIP dangereux"):
            web.safe_extract_zip(archive_path, destination)
        self.assertFalse((self.root / "outside.txt").exists())

    def test_rejected_zip_import_cleans_staging_directory(self):
        archive_buffer = io.BytesIO()
        with zipfile.ZipFile(archive_buffer, "w") as archive:
            archive.writestr("../outside.txt", "unsafe")

        job = DummyJob()
        with self.assertRaisesRegex(RuntimeError, "Chemin ZIP dangereux"):
            web.import_zip_modules_job(
                job,
                self.project,
                "unsafe.zip",
                archive_buffer.getvalue(),
            )

        staging_root = web.project_staging_imports_root(self.project)
        self.assertFalse(any(staging_root.iterdir()))
        self.assertTrue(any("Archive temporaire nettoyée" in line for line in job.lines))


class PathScopeTests(unittest.TestCase):
    def test_path_scope_matches_path_is_relative_to(self):
        # Mêmes réponses que pathlib pour les chemins du système courant, casse comprise :
        # la CI rejoue ce test sous Windows, où pathlib ignore la casse.
        root = Path(tempfile.gettempdir()).resolve()
        anchor = Path(root.anchor)
        parents = [
            anchor,
            root / "odoo" / "addons-store",
            root / "odoo" / "addons-store" / "odoo_entreprise",
            root / "odoo" / "addons",
        ]
        paths = [
            anchor,
            root,
            root / "odoo" / "addons-store",
            root / "odoo" / "addons-store" / "sale",
            root / "odoo" / "addons-store" / "odoo_entreprise" / "account",
            root / "odoo" / "addons-store-old" / "sale",
            root / "odoo" / "addons" / "sale",
            root / "odoo" / "addons-store" / ".." / "addons" / "sale",
            Path(str(root / "odoo" / "ADDONS-STORE" / "sale")),
            Path(str(root / "odoo" / "Addons-Store").upper()),
        ]
        for parent in parents:
            contains = web.path_scope(parent)
            for path in paths:
                with self.subTest(parent=str(parent), path=str(path)):
                    self.assertEqual(web.path_is_relative_to(path, parent), contains(path))


if __name__ == "__main__":
    unittest.main()
