import tempfile
import unittest
from pathlib import Path

from sync_archive_index import SyncError, collect_entries, sync_archive_index


class SyncArchiveIndexTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.archive_dir = self.root / "archives"
        self.archive_dir.mkdir()
        self.target_repo = self.root / "Satoshi-main"
        (self.target_repo / ".github").mkdir(parents=True)
        (self.target_repo / ".git").mkdir()
        (self.target_repo / ".github" / "copilot-instructions.md").write_text(
            "# Copilot instructions\n", encoding="utf-8"
        )

    def tearDown(self):
        self.temp_dir.cleanup()

    def write_archive(self, name, url="https://example.com/article", title="Example article", body="PRIVATE ARTICLE BODY"):
        path = self.archive_dir / name
        path.write_text(f"URL: {url}\nTitle: {title}\n\n{body}\n", encoding="utf-8")
        return path

    def test_writes_metadata_only_and_is_idempotent(self):
        self.write_archive("20261222_120000_abcdef012345.txt", title="A <reference>")

        memory_file, changed, count = sync_archive_index(self.archive_dir, self.target_repo)
        content = memory_file.read_text(encoding="utf-8")

        self.assertTrue(changed)
        self.assertEqual(count, 1)
        self.assertIn("A &lt;reference&gt;", content)
        self.assertIn("https://example.com/article", content)
        self.assertIn("SHA-256:", content)
        self.assertNotIn("PRIVATE ARTICLE BODY", content)

        _, changed_again, count_again = sync_archive_index(self.archive_dir, self.target_repo)
        self.assertFalse(changed_again)
        self.assertEqual(count_again, 1)

    def test_preserves_manual_memory_and_replaces_only_marked_section(self):
        self.write_archive("20261222_120000_abcdef012345.txt", title="Current reference")
        memory_file = self.target_repo / "MEMORY.md"
        memory_file.write_text(
            "# Personal notes\n\nKeep this text.\n\n"
            "<!-- BEGIN CODE ARARH ARCHIVE INDEX -->\nold generated data\n"
            "<!-- END CODE ARARH ARCHIVE INDEX -->\n",
            encoding="utf-8",
        )

        sync_archive_index(self.archive_dir, self.target_repo)
        content = memory_file.read_text(encoding="utf-8")

        self.assertIn("Keep this text.", content)
        self.assertIn("Current reference", content)
        self.assertNotIn("old generated data", content)

    def test_rejects_malformed_archives_before_writing(self):
        (self.archive_dir / "bad.txt").write_text("not an archive header\n", encoding="utf-8")

        with self.assertRaises(SyncError):
            collect_entries(self.archive_dir)

        self.assertFalse((self.target_repo / "MEMORY.md").exists())

    def test_no_archives_leaves_target_unchanged(self):
        with self.assertRaises(SyncError):
            sync_archive_index(self.archive_dir, self.target_repo)

        self.assertFalse((self.target_repo / "MEMORY.md").exists())


if __name__ == "__main__":
    unittest.main()
