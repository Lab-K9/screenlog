import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from screenlog.file_activity import FileActivity
from screenlog.runtime import load_runtime_settings


class FileActivityTests(unittest.TestCase):
    def test_scans_only_allowed_metadata_and_uses_opaque_ids_across_moves(self):
        with TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as tmp:
            root = Path(tmp).resolve() / "safe"
            root.mkdir()
            excluded = root / "omit"
            excluded.mkdir()
            isolated = root / "customer"
            isolated.mkdir()
            watcher = FileActivity((root,), (excluded,))
            self.assertEqual(watcher.sample()[0][1:], ("baseline", []))

            item = root / "draft.md"
            item.write_text("synthetic document content")
            (root / ".env").write_text("synthetic value")
            (root / "id_ed25519").write_text("synthetic value")
            (root / "certificate.pem").write_text("synthetic value")
            (excluded / "nested.md").write_text("synthetic value")
            (isolated / "nested.md").write_text("synthetic value")
            (root / "linked").symlink_to(excluded)
            outside = root.parent / "outside.md"
            outside.write_text("synthetic value")
            os.link(outside, root / "hardlinked.md")

            root_id, status, changes = watcher.sample()[0]
            self.assertEqual(status, "changed")
            self.assertEqual(len(changes), 1)
            added = changes[0]
            self.assertEqual(added["operation"], "appeared")
            self.assertNotIn("draft.md", str(added))
            self.assertNotIn("content", str(added))
            self.assertEqual(added["size_bytes"], item.stat().st_size)

            item.write_text("updated synthetic text plus additional length")
            update = watcher.sample()[0][2][0]
            self.assertEqual(update["operation"], "updated")
            self.assertEqual(update["file_id"], added["file_id"])
            moved = root / "renamed.md"
            item.rename(moved)
            new_root_id, status, changes = watcher.sample()[0]
            self.assertEqual(new_root_id, root_id)
            self.assertEqual(status, "changed")
            self.assertEqual(changes[0]["operation"], "moved")
            self.assertEqual(changes[0]["previous_path_id"], added["path_id"])
            self.assertEqual(changes[0]["file_id"], added["file_id"])

            moved.rename(excluded / moved.name)
            self.assertEqual(watcher.sample()[0][2][0]["operation"], "disappeared")
            self.assertEqual(watcher.sample()[0][1:], ("unchanged", []))

    def test_unavailable_scan_does_not_report_false_removals_or_bridge_gap(self):
        with TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as tmp:
            root = Path(tmp).resolve() / "allowed"
            root.mkdir()
            watcher = FileActivity((root,), (), max_entries=1)
            self.assertEqual(watcher.sample()[0][1], "baseline")
            (root / "a").touch()
            (root / "b").touch()
            self.assertEqual(watcher.sample()[0][1:], ("scan_limit", []))
            (root / "b").unlink()
            self.assertEqual(watcher.sample()[0][1:], ("baseline", []))
            root.rename(root.with_name("renamed"))
            root.symlink_to(root.with_name("renamed"))
            self.assertEqual(watcher.sample()[0][1:], ("unavailable", []))

    def test_invalid_path_policy_disables_roots(self):
        settings = load_runtime_settings({"file_roots": ["/allowed/root"], "excluded_file_paths": "invalid"})
        self.assertEqual(settings.file_roots, ())
        settings = load_runtime_settings({"file_roots": ["relative/path"]})
        self.assertEqual(settings.file_roots, ())
