import os
import tempfile
import unittest
import warnings
from pathlib import Path

from odoo_manager_core.manifests import parse_manifest_text, read_manifest_dict


class ParseManifestTextTests(unittest.TestCase):
    def test_invalid_escape_is_read_without_warning(self):
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            manifest = parse_manifest_text("{'name': 'A', 'description': 'a\\ b'}")
        self.assertEqual(manifest["description"], "a\\ b")


class ReadManifestDictTests(unittest.TestCase):
    def test_cached_until_file_changes(self):
        with tempfile.TemporaryDirectory() as folder:
            manifest = Path(folder) / "__manifest__.py"
            manifest.write_text("{'name': 'A'}", encoding="utf-8")
            self.assertEqual(read_manifest_dict(folder)["name"], "A")
            self.assertIs(read_manifest_dict(folder), read_manifest_dict(folder))
            manifest.write_text("{'name': 'Bb'}", encoding="utf-8")
            os.utime(manifest, ns=(1, 1))
            self.assertEqual(read_manifest_dict(folder)["name"], "Bb")
            self.assertEqual(read_manifest_dict(Path(folder) / "absent"), {})


if __name__ == "__main__":
    unittest.main()
