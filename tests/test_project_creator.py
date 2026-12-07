import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from odoo_manager_core.config import ManagerSettings
from odoo_manager_core.project_creator import (
    ProjectCreator,
    abandoned_staging_entries,
    normalize_project_name,
    staging_directory,
    validate_git_ref,
    validate_gitlab_repository,
    validate_module_repository_url,
    validate_new_project_name,
    validate_rika_instance,
)
from odoo_manager_core.project_service import ProjectService


def without_wsl_cwd(command):
    command = list(command)
    if "--cd" in command and "--exec" in command:
        cd_index = command.index("--cd")
        if cd_index < command.index("--exec") and cd_index + 1 < len(command):
            del command[cd_index : cd_index + 2]
    return command


def fake_wsl_command_with_cwd(command, _cwd, _settings, _workspace=None):
    """Keep creator tests independent from the runner's installed WSL distributions."""
    command = [str(argument) for argument in command]
    exec_index = command.index("--exec")
    return [*command[:exec_index], "--cd", "/mnt/c/Odoo", *command[exec_index:]]


class FakeRunner:
    def __init__(self, fail_repository="", wsl_path_exists=False):
        self.fail_repository = fail_repository
        self.wsl_path_exists = wsl_path_exists
        self.commands = []
        self.batch_script = ""
        self.search_root = None

    def capture(self, command, cwd=None, timeout=10):
        self.commands.append(command)
        if "test" in command:
            return (0, "") if self.wsl_path_exists else (1, "")
        return 0, "git version 2.50.0"

    def stream(self, command, cwd=None, log=None):
        self.commands.append(command)
        if "ln" in command or "rm" in command:
            return 0
        if "sh" in command:
            scripts = list(Path(self.search_root or cwd).rglob(".odoo_manager_links.sh"))
            self.batch_script = scripts[0].read_text(encoding="utf-8") if scripts else ""
            return 0
        repository = next((item for item in command if isinstance(item, str) and item.endswith(".git")), "")
        if repository == self.fail_repository:
            return 1
        destination = Path(command[-1])
        destination.mkdir(parents=True)
        if repository.endswith("docker-odoo-local.git"):
            (destination / "docker-compose.yml").write_text("container_name: odoo-XXXXXX\n", encoding="utf-8")
            (destination / "odoo.conf").write_text("db_host = postgresql-XXXXXX\n", encoding="utf-8")
        elif repository.endswith("/odoo.git"):
            release = destination / "odoo" / "release.py"
            release.parent.mkdir(parents=True)
            release.write_text("version_info = (19, 0, 0)\n", encoding="utf-8")
        elif repository.endswith("odoo_entreprise.git"):
            module = destination / "web_enterprise"
            module.mkdir()
            (module / "__manifest__.py").write_text("{}\n", encoding="utf-8")
        else:
            module = destination / "custom_module"
            module.mkdir()
            (module / "__manifest__.py").write_text("{}\n", encoding="utf-8")
        return 0


class ProjectCreatorTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temporary.name)
        self.settings = ManagerSettings.from_dict({}, self.workspace)
        wsl_cwd_patcher = mock.patch(
            "odoo_manager_core.project_service.wsl_command_with_cwd",
            new=fake_wsl_command_with_cwd,
        )
        wsl_cwd_patcher.start()
        self.addCleanup(wsl_cwd_patcher.stop)

    def tearDown(self):
        self.temporary.cleanup()

    def creator(self, runner=None):
        runner = runner or FakeRunner()
        runner.search_root = self.workspace
        service = ProjectService(self.settings, self.workspace, runner=runner)
        return ProjectCreator(self.settings, self.workspace, service)

    def test_standard_project_is_created_atomically_with_relative_enterprise_links(self):
        runner = FakeRunner()
        target = self.creator(runner).create("demo_v19", "19.0")

        self.assertTrue((target / "docker-compose.yml").exists())
        self.assertIn("odoo-demo_v19", (target / "docker-compose.yml").read_text(encoding="utf-8"))
        link = target / "odoo" / "addons" / "web_enterprise"
        self.assertTrue(link.is_symlink())
        self.assertEqual(Path("../addons-store/odoo_entreprise/web_enterprise"), link.readlink())
        self.assertFalse((self.workspace / ".odoo_manager_staging").exists())
        clone_commands = [command for command in runner.commands if "clone" in command]
        self.assertTrue(clone_commands)
        for command in clone_commands:
            for setting in (
                "core.longpaths=true",
                "core.fscache=true",
                "core.preloadindex=true",
                "core.autocrlf=false",
                "gc.auto=0",
            ):
                self.assertIn(setting, command)
            # --progress fait écrire l'avancement à Git hors terminal ; longpaths reste le
            # premier réglage, il conditionne la réussite du clone sous Windows.
            self.assertEqual(
                command[command.index("clone") + 1 : command.index("clone") + 4],
                ["--progress", "--config", "core.longpaths=true"],
            )
            self.assertIn("--no-tags", command)

    @mock.patch("odoo_manager_core.project_creator.find_wsl_executable_distribution", return_value="Ubuntu")
    @mock.patch("odoo_manager_core.project_creator.platform_id", return_value="windows")
    def test_wsl_workspace_uses_linux_git_without_manual_execution_mode(self, _platform, _wsl_git):
        workspace = r"\\wsl.localhost\Ubuntu\home\demo\Odoo-projects"
        settings = ManagerSettings.from_dict({"execution_mode": "native"}, workspace)
        service = ProjectService(settings, Path(workspace), runner=FakeRunner())
        creator = ProjectCreator(settings, workspace, service)

        command = creator.git("clone", "repo.git", "/home/demo/project")

        self.assertEqual(command[:5], ["wsl.exe", "-d", "Ubuntu", "--exec", "git"])
        self.assertEqual(
            creator.command_path(workspace + r"\DEMO"),
            "/home/demo/Odoo-projects/DEMO",
        )

    def test_gitlab_addons_are_cloned_to_store_and_linked(self):
        target = self.creator().create(
            "client_v19",
            "19.0",
            source_type="gitlab",
            repository_url="ssh://git@gitlab.sudokeys.com:10022/sudokeys/client-addons.git",
            repository_branch="19.0",
        )

        link = target / "odoo" / "addons" / "custom_module"
        self.assertTrue(link.is_symlink())
        self.assertEqual(Path("../addons-store/client-addons/custom_module"), link.readlink())

    def test_rika_project_detects_version_and_reuses_downloaded_tree(self):
        runner = FakeRunner()
        creator = self.creator(runner)

        def download(instance, login, password, temporary, log=None, requested_version=""):
            self.assertEqual((instance, login, password), ("prod01", "user@example.com", "secret"))
            source = Path(temporary) / "rika" / instance
            release = source / "odoo" / "odoo" / "release.py"
            release.parent.mkdir(parents=True)
            release.write_text("version_info = (18, 0, 0)\n", encoding="utf-8")
            return source, "18.0"

        with mock.patch.object(creator, "download_rika_project", side_effect=download):
            target = creator.create(
                "rika_copy",
                "",
                source_type="rika",
                rika_instance="prod01",
                rika_login="user@example.com",
                rika_password="secret",
            )

        self.assertTrue((target / "odoo" / "odoo" / "odoo" / "release.py").is_file())
        template_clone = next(command for command in runner.commands if "clone" in command)
        self.assertIn("18.0", template_clone)
        self.assertFalse(any("odoo_entreprise.git" in command for command in runner.commands))

    def test_rika_archive_rejects_parent_directory_escape(self):
        archive = self.workspace / "unsafe.zip"
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr("../outside.txt", "unsafe")

        with self.assertRaisesRegex(RuntimeError, "chemin non sécurisé"):
            ProjectCreator.extract_rika_archive(archive, self.workspace / "extract")

    def test_rika_version_comes_from_the_copy_and_ignores_no_choice(self):
        from odoo_manager_core.project_creator import resolve_rika_version

        self.assertEqual(resolve_rika_version("19.0", ""), "19.0")
        self.assertEqual(resolve_rika_version("", "15.0"), "15.0")

    def test_rika_version_mismatch_with_the_chosen_version_is_refused(self):
        from odoo_manager_core.project_creator import resolve_rika_version

        with self.assertRaisesRegex(RuntimeError, "instance RIKA est en Odoo 19.0.*pas en Odoo 15.0"):
            resolve_rika_version("19.0", "15.0")

    def test_rika_version_unknown_without_a_choice_asks_for_one(self):
        from odoo_manager_core.project_creator import resolve_rika_version

        with self.assertRaisesRegex(RuntimeError, "Choisis la version"):
            resolve_rika_version("", "")

    def test_rika_version_falls_back_on_the_odoo_git_branch(self):
        from odoo_manager_core.project_creator import detected_odoo_version

        root = self.workspace / "copy"
        head = root / "odoo" / ".git" / "HEAD"
        head.parent.mkdir(parents=True)
        head.write_text("ref: refs/heads/15.0\n", encoding="utf-8")

        self.assertEqual(detected_odoo_version(root), "15.0")
        self.assertEqual(detected_odoo_version(self.workspace / "empty"), "")

    def _rika_archive_with_links(self, links):
        archive = self.workspace / "links.zip"
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr("prod01/odoo/addons-store/repo/mod/__manifest__.py", "{}")
            for name, target in links.items():
                link = zipfile.ZipInfo(name)
                link.external_attr = 0o120777 << 16
                bundle.writestr(link, target)
        return archive

    def test_rika_archive_recreates_relative_symbolic_links_inside_the_copy(self):
        archive = self._rika_archive_with_links({"prod01/odoo/addons/mod": "../addons-store/repo/mod"})
        extract = self.workspace / "extract"

        ProjectCreator.extract_rika_archive(archive, extract)

        link = extract / "prod01" / "odoo" / "addons" / "mod"
        self.assertTrue(link.is_symlink())
        self.assertTrue((link / "__manifest__.py").is_file())

    def test_rika_archive_extraction_reports_its_progress(self):
        archive = self._rika_archive_with_links({})
        logs = []

        ProjectCreator.extract_rika_archive(archive, self.workspace / "extract", log=logs.append)

        self.assertTrue(any(line.startswith("Décompression de 1 fichier(s)") for line in logs))
        self.assertIn("Décompression terminée.", logs)

    def test_rika_archive_skips_symbolic_links_leaving_the_copy_and_reports_them(self):
        archive = self._rika_archive_with_links(
            {
                "prod01/odoo/addons/absolute": "/etc",
                "prod01/odoo/addons/escape": "../../../../outside",
            }
        )
        logs = []

        ProjectCreator.extract_rika_archive(archive, self.workspace / "extract", log=logs.append)

        addons = self.workspace / "extract" / "prod01" / "odoo" / "addons"
        self.assertFalse((addons / "absolute").exists() or (addons / "absolute").is_symlink())
        self.assertFalse((addons / "escape").is_symlink())
        self.assertTrue(any("non recréés (2)" in line for line in logs))

    @mock.patch("odoo_manager_core.project_creator.platform_id", return_value="windows")
    @mock.patch("odoo_manager_core.project_creator.host_executable_available", return_value=False)
    @mock.patch("odoo_manager_core.project_creator.wsl_execution_path")
    def test_wsl_mode_creates_relative_links_through_linux(
        self,
        wsl_execution_path,
        _wsl_available,
        _platform,
    ):
        project = self.workspace / "DEMO"
        module = project / "odoo" / "addons-store" / "custom" / "custom_module"
        addons = project / "odoo" / "addons"
        module.mkdir(parents=True)
        addons.mkdir(parents=True)
        (module / "__manifest__.py").write_text("{}\n", encoding="utf-8")
        wsl_execution_path.return_value = "/mnt/c/Odoo/DEMO/odoo/addons/custom_module"
        runner = FakeRunner()
        settings = ManagerSettings.from_dict(
            {"execution_mode": "wsl", "wsl_distribution": "Ubuntu"},
            self.workspace,
        )
        creator = ProjectCreator(settings, self.workspace, ProjectService(settings, self.workspace, runner=runner))

        linked = creator.link_modules(module.parent, addons)

        self.assertEqual(linked, 1)
        self.assertEqual(
            without_wsl_cwd(runner.commands[-1]),
            [
                "wsl.exe",
                "-d",
                "Ubuntu",
                "--exec",
                "ln",
                "-s",
                "../addons-store/custom/custom_module",
                "/mnt/c/Odoo/DEMO/odoo/addons/custom_module",
            ],
        )

    @mock.patch("odoo_manager_core.project_creator.host_executable_available", return_value=False)
    @mock.patch.object(Path, "symlink_to", side_effect=OSError("privilege missing"))
    @mock.patch("odoo_manager_core.project_creator.platform_id", return_value="windows")
    @mock.patch(
        "odoo_manager_core.project_creator.wsl_execution_path",
        return_value="/mnt/c/Odoo/DEMO/odoo/addons/custom_module",
    )
    def test_native_windows_falls_back_to_wsl_for_relative_links(
        self,
        _wsl_execution_path,
        _platform,
        _symlink,
        _wsl_available,
    ):
        project = self.workspace / "DEMO"
        module = project / "odoo" / "addons-store" / "custom" / "custom_module"
        addons = project / "odoo" / "addons"
        module.mkdir(parents=True)
        addons.mkdir(parents=True)
        (module / "__manifest__.py").write_text("{}\n", encoding="utf-8")
        runner = FakeRunner()
        creator = self.creator(runner)

        linked = creator.link_modules(module.parent, addons)

        self.assertEqual(linked, 1)
        self.assertEqual(
            without_wsl_cwd(runner.commands[-1]),
            [
                "wsl.exe",
                "--exec",
                "ln",
                "-s",
                "../addons-store/custom/custom_module",
                "/mnt/c/Odoo/DEMO/odoo/addons/custom_module",
            ],
        )

    # Mode développeur désactivé : Windows refuse les liens natifs.
    @mock.patch("odoo_manager_core.project_creator.native_symlinks_supported", return_value=False)
    @mock.patch("odoo_manager_core.project_creator.wsl_execution_path", return_value="/mnt/c/Odoo/DEMO/odoo/addons")
    @mock.patch("odoo_manager_core.project_creator.host_executable_available", return_value=True)
    @mock.patch("odoo_manager_core.project_creator.platform_id", return_value="windows")
    def test_windows_batches_all_addon_links_in_one_wsl_process(
        self,
        _platform,
        _wsl_available,
        _wsl_execution_path,
        _native_links_refused,
    ):
        project = self.workspace / "DEMO"
        source = project / "odoo" / "addons-store" / "custom"
        addons = project / "odoo" / "addons"
        addons.mkdir(parents=True)
        for name in ("module_alpha", "module_beta"):
            module = source / name
            module.mkdir(parents=True)
            (module / "__manifest__.py").write_text("{}\n", encoding="utf-8")
        runner = FakeRunner()
        creator = self.creator(runner)

        linked = creator.link_modules(source, addons)

        self.assertEqual(linked, 2)
        shell_commands = [command for command in runner.commands if "sh" in command]
        self.assertEqual(len(shell_commands), 1)
        self.assertEqual(runner.batch_script.count("ln -s --"), 2)
        self.assertIn("Préparation des liens: 2/2", runner.batch_script)
        self.assertFalse((addons / ".odoo_manager_links.sh").exists())

    @mock.patch("odoo_manager_core.project_creator.platform_id", return_value="linux")
    def test_module_refused_by_odoo_is_linked_under_the_accepted_name(self, _platform):
        # Dépôt dont la racine est le module : son dossier porte le nom du dépôt, tiret compris.
        project = self.workspace / "DEMO"
        module = project / "odoo" / "addons-store" / "sudokeys-recette"
        addons = project / "odoo" / "addons"
        module.mkdir(parents=True)
        addons.mkdir(parents=True)
        (module / "__manifest__.py").write_text("{}\n", encoding="utf-8")
        logs = []

        linked = self.creator(FakeRunner()).link_modules(module, addons, log=logs.append)

        self.assertEqual(1, linked)
        self.assertEqual(["sudokeys_recette"], [entry.name for entry in addons.iterdir()])
        self.assertTrue((addons / "sudokeys_recette" / "__manifest__.py").is_file())
        self.assertTrue(any("relié sous le nom sudokeys_recette" in line for line in logs))

    @mock.patch("odoo_manager_core.project_creator.platform_id", return_value="linux")
    def test_repository_name_does_not_replace_module_namespace(self, _platform):
        project = self.workspace / "DEMO"
        module = project / "odoo" / "addons-store" / "sudokeys-recette"
        addons = project / "odoo" / "addons"
        (module / "static/src").mkdir(parents=True)
        addons.mkdir(parents=True)
        (module / "__manifest__.py").write_text(
            "{'name': 'Recette', 'assets': {'web.assets_backend': ['sudokeys_uat/static/src/**/*']}}",
            encoding="utf-8",
        )

        linked = self.creator(FakeRunner()).link_modules(module, addons)

        self.assertEqual(1, linked)
        self.assertTrue((addons / "sudokeys_uat").is_symlink())
        self.assertFalse((addons / "sudokeys_recette").exists())

    def test_module_directories_ignores_hidden_directories(self):
        source = self.workspace / "repository"
        for relative in ("module_alpha", ".sandcastle/module_alpha", ".venv/lib/module_beta"):
            module = source / relative
            module.mkdir(parents=True)
            (module / "__manifest__.py").write_text("{}\n", encoding="utf-8")

        found = ProjectCreator.module_directories(source)

        self.assertEqual([path.relative_to(source).as_posix() for path in found], ["module_alpha"])

    def test_clone_reuses_objects_from_existing_local_repository(self):
        existing = self.workspace / "EXISTING" / "odoo" / "odoo"
        git_dir = existing / ".git"
        git_dir.mkdir(parents=True)
        (git_dir / "config").write_text(
            '[remote "origin"]\n    url = ssh://git@gitlab.sudokeys.com:10022/sudokeys/odoo.git\n',
            encoding="utf-8",
        )
        runner = FakeRunner()
        creator = self.creator(runner)
        destination = self.workspace / "NEW" / "odoo" / "odoo"

        creator.clone(
            "ssh://git@gitlab.sudokeys.com:10022/sudokeys/odoo.git",
            "19.0",
            destination,
        )

        clone_command = next(command for command in runner.commands if "clone" in command)
        reference_index = clone_command.index("--reference-if-able")
        self.assertEqual(Path(clone_command[reference_index + 1]), existing.resolve())
        self.assertIn("--dissociate", clone_command)

    @mock.patch.object(Path, "exists", side_effect=OSError(1920, "unreadable WSL symlink"))
    @mock.patch.object(Path, "is_symlink", side_effect=OSError(1920, "unreadable WSL symlink"))
    @mock.patch("odoo_manager_core.project_creator.platform_id", return_value="windows")
    @mock.patch(
        "odoo_manager_core.project_creator.wsl_execution_path",
        return_value="/mnt/c/Odoo/DEMO/odoo/addons/account_3way_match",
    )
    def test_windows_detects_wsl_link_when_pathlib_returns_winerror_1920(
        self,
        _wsl_execution_path,
        _platform,
        _is_symlink,
        _exists,
    ):
        runner = FakeRunner(wsl_path_exists=True)
        creator = self.creator(runner)

        exists = creator.path_entry_exists(self.workspace / "DEMO" / "odoo" / "addons" / "account_3way_match")

        self.assertTrue(exists)
        self.assertEqual(
            without_wsl_cwd(runner.commands[-1]),
            [
                "wsl.exe",
                "--exec",
                "test",
                "-e",
                "/mnt/c/Odoo/DEMO/odoo/addons/account_3way_match",
            ],
        )

    @mock.patch.object(Path, "is_symlink", side_effect=OSError(1920, "unreadable WSL symlink"))
    @mock.patch("odoo_manager_core.project_creator.platform_id", return_value="windows")
    @mock.patch(
        "odoo_manager_core.project_creator.wsl_execution_path",
        return_value="/mnt/c/Odoo/DEMO/odoo/addons/account_3way_match",
    )
    def test_windows_removes_unreadable_wsl_link_via_wsl(
        self,
        _wsl_execution_path,
        _platform,
        _is_symlink,
    ):
        runner = FakeRunner()
        creator = self.creator(runner)

        creator.remove_path_entry(self.workspace / "DEMO" / "odoo" / "addons" / "account_3way_match")

        self.assertEqual(
            without_wsl_cwd(runner.commands[-1]),
            [
                "wsl.exe",
                "--exec",
                "rm",
                "-rf",
                "--",
                "/mnt/c/Odoo/DEMO/odoo/addons/account_3way_match",
            ],
        )

    def test_failed_clone_leaves_no_partial_project(self):
        runner = FakeRunner(fail_repository="ssh://git@gitlab.sudokeys.com:10022/sudokeys/odoo.git")

        with self.assertRaisesRegex(RuntimeError, "clé SSH"):
            self.creator(runner).create("broken", "19.0")

        self.assertFalse((self.workspace / "broken").exists())
        self.assertFalse((self.workspace / ".odoo_manager_staging").exists())

    def test_older_and_newer_supported_versions_clone_their_own_template_branch(self):
        for version in ("12.0", "14.0", "20.0"):
            with self.subTest(version=version):
                runner = FakeRunner()

                target = self.creator(runner).create(f"demo_v{version[:2]}", version)

                template_clone = next(command for command in runner.commands if "clone" in command)
                self.assertEqual(template_clone[template_clone.index("--branch") + 1], version)
                self.assertTrue((target / "docker-compose.yml").exists())

    def test_inputs_are_strictly_validated(self):
        for invalid in ("", ".hidden", "name with spaces", "../demo", "Demo", "DEMO_V19", "démo"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                validate_new_project_name(invalid)
        for invalid in ("master;rm", "../master", "feature..test"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                validate_git_ref(invalid)
        with self.assertRaises(ValueError):
            validate_gitlab_repository("https://example.com/repository.git")
        for valid in (
            "ssh://git@gitlab.sudokeys.com:10022/OCA/pos.git",
            "https://github.com/OCA/pos",
            "https://github.com/OCA/pos.git/",
            "git@github.com:OCA/pos.git",
        ):
            with self.subTest(valid=valid):
                self.assertEqual(validate_module_repository_url(valid), valid.rstrip("/"))
        for invalid in (
            "https://example.com/OCA/pos.git",
            "https://github.com/OCA",
            "https://github.com/OCA/pos/tree/18.0",
            "https://github.com/../pos",
            "http://github.com/OCA/pos",
            "https://github.com/OCA/pos;rm",
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                validate_module_repository_url(invalid)
        for invalid in ("", "../prod01", "https://rika.sudokeys.com/prod01", "prod 01"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                validate_rika_instance(invalid)


if __name__ == "__main__":
    unittest.main()


class AbandonedStagingTests(unittest.TestCase):
    """Une création interrompue laisse son dossier de préparation : 6,8 Go relevés sur un poste."""

    def entries(self, ages_in_hours):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            staging = staging_directory(workspace)
            staging.mkdir()
            now = 1_700_000_000.0
            for index, age in enumerate(ages_in_hours):
                directory = staging / f"PROJET-{index}"
                directory.mkdir()
                (directory / "project").mkdir()
                os.utime(directory, (now - age * 3600, now - age * 3600))
            return [entry["name"] for entry in abandoned_staging_entries(workspace, now=now)]

    def test_reports_old_directories_and_spares_a_creation_in_progress(self):
        self.assertEqual(["PROJET-0", "PROJET-2"], self.entries([5, 0.1, 48]))

    def test_workspace_without_staging_directory_reports_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual([], abandoned_staging_entries(Path(tmp)))


class ProjectNameNormalizationTests(unittest.TestCase):
    def test_names_typed_in_capitals_become_valid_addresses(self):
        # Même règle que lib/project-name.ts dans l'interface.
        cases = {
            "MABONNEETOILE": "mabonneetoile",
            "CLIENT V19": "client_v19",
            "Société Générale  v16": "societe_generale_v16",
            "Cœur d'Alène": "coeur_d_alene",
            "__-.client.v19-test_2__": "client.v19-test_2",
        }
        for typed, expected in cases.items():
            with self.subTest(typed=typed):
                self.assertEqual(expected, normalize_project_name(typed))
                self.assertEqual(expected, validate_new_project_name(normalize_project_name(typed)))
        self.assertEqual("", normalize_project_name("  "))
        self.assertEqual(63, len(normalize_project_name("x" * 80)))
