import io
import json
import os
import tarfile
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from tools import lock_collections


class LockCollectionsTest(unittest.TestCase):
    def test_comments_and_blank_lines_do_not_count(self):
        text = "---\n# why\ncollections:\n\n  # which\n  - name: a.b  \n"
        self.assertEqual(
            lock_collections.significant_lines(text), ["collections:", "  - name: a.b"]
        )

    def test_the_module_extension_finds_the_same_lines(self):
        self.assertEqual(
            lock_collections.significant_lines(json.loads(os.environ["SAMPLE"])),
            json.loads(os.environ["SIGNIFICANT_LINES"]),
        )

    def test_only_a_collections_section_can_be_locked(self):
        for text in ("- a.role", "roles: [a.role]", "{collections: [a.b], roles: [a.role]}", ""):
            with self.subTest(text), self.assertRaises(SystemExit):
                lock_collections.check_requirements(text)

    def test_the_server_says_where_its_api_is(self):
        def serve(pages):
            def fetch(url):
                if url not in pages:
                    raise urllib.error.HTTPError(url, 404, "", None, None)
                return pages[url]

            return mock.patch.object(lock_collections, "fetch", fetch)

        with serve({"https://a.example/api/": {"available_versions": {"v3": "v3/"}}}):
            api = lock_collections.collections_api("https://a.example")
        self.assertEqual(api, "https://a.example/api/v3/collections/")
        hub = "https://b.example/api/galaxy/content/published"
        with serve({f"{hub}/": {"available_versions": {"v3": "v3/"}}}):
            self.assertEqual(lock_collections.collections_api(hub), f"{hub}/v3/collections/")
        with serve({}), self.assertRaises(SystemExit):
            lock_collections.collections_api("https://c.example")
        page = {"download_url": "/files/a-b-1.tar.gz", "artifact": {"sha256": "0"}}
        with serve({f"{api}a/b/versions/1/": page}):
            found = lock_collections.published(api, "a.b", "1")
        self.assertEqual(found, ("https://a.example/files/a-b-1.tar.gz", "0"))

    def test_only_galaxy_collections_can_be_locked(self):
        lock_collections.check_requirements("collections: [a.b, {name: c.d, version: '1.0'}]")
        for entry in (
            "{name: 'https://example.com/a.tar.gz', type: url}",
            "{name: 'git+https://example.com/a.git', type: git}",
            "./local",
            "A.b",
            "a.1b",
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
