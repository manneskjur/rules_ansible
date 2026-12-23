import os
import stat
import tempfile
import unittest
from pathlib import Path

from rules_ansible.launcher.tree import Tree, TreeError, writable_copy


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


class TreeTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(dir=os.environ.get("TEST_TMPDIR")))
        self.addCleanup(os.umask, os.umask(0o022))

    def tree(self, *lines: str) -> Tree:
        """A tree whose files exist with modes that are wrong on purpose."""
        manifest = self.root / "manifest"
        manifest.write_text("".join(line + "\n" for line in lines))
        for line in lines:
            kind, _, path = line.partition("\t")
            if kind == "file":
                source = self.root / "runfiles" / ("main" + path if path[0] == "/" else path)
                source.parent.mkdir(parents=True, exist_ok=True)
                source.write_text(path)
                source.chmod(0o555)
        return Tree.load(manifest)

    def stage(self, tree: Tree) -> Path:
        destination = self.root / "stage"
        self.assertTrue(tree.stage(self.root / "runfiles", "main", destination))
        return destination

    def test_modes_ignore_the_source_and_the_umask(self):
        tree = self.tree("file\t/roles/a/tasks/main.yml", "file\t/run.sh", "executable\t/run.sh")
        for umask in (0o000, 0o077):
            with self.subTest(umask=oct(umask)):
                os.umask(umask)
                stage = self.stage(tree)
                self.assertEqual(mode(stage / "roles/a/tasks/main.yml"), 0o644)
                self.assertEqual(mode(stage / "run.sh"), 0o755)
                self.assertEqual(mode(stage / "roles/a"), 0o755)
                self.assertEqual(mode(stage), 0o755)

    def test_staging_twice_replaces_files(self):
        tree = self.tree("file\t/a")
        self.stage(tree)
        self.assertEqual((self.stage(tree) / "a").read_text(), "/a")

    def test_files_of_other_repositories_are_apart(self):
        self.assertEqual(self.tree().staged_path("other+/a/b"), "external/other+/a/b")

    def test_the_nearest_root_moves_a_file(self):
        tree = self.tree("root\tcol\tansible_collections/a/b", "root\tcol/inner\tx")
        self.assertEqual(
            tree.staged_path("/col/plugins/p.py"), "ansible_collections/a/b/plugins/p.py"
        )
        self.assertEqual(tree.staged_path("/col/inner/p"), "x/p")
        self.assertEqual(tree.staged_path("/column/p"), "column/p")

    def test_the_workspace_itself_can_be_a_root(self):
        tree = self.tree("root\t\tansible_collections/a/b")
        self.assertEqual(tree.staged_path("/plugins/p.py"), "ansible_collections/a/b/plugins/p.py")
        self.assertEqual(tree.staged_path("/galaxy.yml"), "ansible_collections/a/b/galaxy.yml")

    def test_two_files_in_one_place_are_an_error(self):
        tree = self.tree("root\ta\tb", "file\t/a/x", "file\t/b/x")
        with self.assertRaisesRegex(TreeError, "/a/x and /b/x"):
            self.stage(tree)

    def test_a_writable_copy_keeps_only_the_executable_bit(self):
        source = self.root / "source"
        (source / "sub").mkdir(parents=True)
        for name, bits in (("plain", 0o444), ("sub/run", 0o555)):
            (source / name).touch()
            (source / name).chmod(bits)
        os.umask(0o077)
        copy = writable_copy(source, self.root / "copy")
        self.assertEqual(mode(copy / "plain"), 0o644)
        self.assertEqual(mode(copy / "sub/run"), 0o755)
        self.assertEqual(mode(copy / "sub"), 0o755)


if __name__ == "__main__":
    unittest.main()
