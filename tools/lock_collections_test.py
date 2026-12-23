import io
import json
import tarfile
import tempfile
import unittest
from pathlib import Path

from tools import lock_collections


class LockCollectionsTest(unittest.TestCase):
    def test_comments_and_blank_lines_do_not_count(self):
        text = "---\n# why\ncollections:\n\n  # which\n  - name: a.b  \n"
        self.assertEqual(
            lock_collections.significant_lines(text), ["collections:", "  - name: a.b"]
        )

    def test_only_galaxy_collections_can_be_locked(self):
        lock_collections.check_requirements("collections: [a.b, {name: c.d, version: '1.0'}]")
        for entry in (
            "{name: 'https://example.com/a.tar.gz', type: url}",
            "{name: 'git+https://example.com/a.git', type: git}",
            "./local",
            "{name: a.b, source: 'https://example.com'}",
        ):
            with self.subTest(entry), self.assertRaises(SystemExit):
                lock_collections.check_requirements(f"collections: [{entry}]")

    def test_an_archive_names_itself_and_its_dependencies(self):
        info = {"namespace": "a", "name": "b", "version": "1.2.3", "dependencies": {"c.d": "*"}}
        content = json.dumps({"collection_info": info}).encode()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "a-b-1.2.3.tar.gz"
            with tarfile.open(path, "w:gz") as archive:
                member = tarfile.TarInfo("MANIFEST.json")
                member.size = len(content)
                archive.addfile(member, io.BytesIO(content))
            self.assertEqual(lock_collections.read_archive(path), ("a.b", "1.2.3", ["c.d"]))


if __name__ == "__main__":
    unittest.main()
