"""Repeatable checks for release versions and provenance (no app launch)."""

import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("buddy_build_metadata", ROOT / "scripts" / "build_metadata.py")
metadata = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(metadata)


class BuildMetadataTests(unittest.TestCase):
    def test_source_version_read_does_not_import_application(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "buddy").mkdir()
            (root / "buddy" / "__init__.py").write_text(
                'raise RuntimeError("This module must never be imported")\n__version__ = "1.2.3"\n',
                encoding="utf-8",
            )
            self.assertEqual(metadata.read_version(root), "1.2.3")

    def test_reject_invalid_windows_version(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "buddy").mkdir()
            for version in ["1.2.3-rc1", "65536.0.0", "1.2", "one.two.three"]:
                (root / "buddy" / "__init__.py").write_text(f"__version__ = {version!r}\n", encoding="utf-8")
                with self.assertRaises(ValueError):
                    metadata.read_version(root)

    def test_pyinstaller_resource_contains_correct_numeric_version(self):
        from PyInstaller.utils.win32.versioninfo import load_version_info_from_text_file

        version = metadata.read_version()
        major, minor, patch = (int(part) for part in version.split("."))
        with tempfile.TemporaryDirectory() as directory:
            resource = Path(directory) / "version.txt"
            metadata.write_text(resource, metadata.pyinstaller_version_resource(version))
            info = load_version_info_from_text_file(str(resource))
            self.assertEqual(info.ffi.fileVersionMS, (major << 16) | minor)
            self.assertEqual(info.ffi.fileVersionLS, patch << 16)
            self.assertEqual(info.ffi.productVersionMS, info.ffi.fileVersionMS)
            self.assertEqual(info.ffi.productVersionLS, info.ffi.fileVersionLS)
            self.assertTrue(info.toRaw())

    def test_manifest_includes_bom_provenance_and_artifact_hashes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Buddy").mkdir()
            exe = root / "Buddy" / "Buddy.exe"
            exe.write_bytes(b"test artifact")
            provenance = root / "runtime.json"
            provenance.write_text(
                '\ufeff' + json.dumps({"version": "test", "source_url": "https://example.invalid", "sha256": "trusted", "files": []}),
                encoding="utf-8",
            )
            manifest = root / "version.json"
            result = subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "build_metadata.py"), "--manifest", str(manifest),
                 "--runtime-provenance", str(provenance), "--release-dir", str(root)],
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(result.stdout, "")
            data = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertEqual(data["version"], metadata.read_version())
            self.assertEqual(data["local_runtime"]["sha256"], "trusted")
            self.assertNotIn("files", data["local_runtime"])
            self.assertEqual(data["artifacts"]["Buddy/Buddy.exe"]["sha256"], metadata.hash_file(exe))
            self.assertEqual(data["installation_scope"], "current-user")


if __name__ == "__main__":
    unittest.main()
