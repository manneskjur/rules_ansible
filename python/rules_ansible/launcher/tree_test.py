import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rules_ansible.launcher.tree import Modes, Tree, TreeError


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


class TreeTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(dir=os.environ.get("TEST_TMPDIR")))
        self.addCleanup(os.umask, os.umask(0o022))

    def tree(self, *lines: str) -> Tree:
        """A tree whose files exist with modes that are wrong on purpose."""
        manifest = self.root / "manifest"
        manifest.write_text("".join(line + "\n" for line in ("workspace\tmain", *lines)))
        for line in lines:
            kind, _, path = line.partition("\t")
            if kind == "file":
                source = self.root / "runfiles" / path
                source.parent.mkdir(parents=True, exist_ok=True)
                source.write_text(path)
                source.chmod(0o555)
        return Tree.load(manifest)

    def stage(self, tree: Tree) -> Path:
        destination = self.root / "stage"
        self.assertIs(tree.stage((self.root / "runfiles").joinpath, destination), Modes.ALL)
        return destination

    def test_modes_ignore_the_source_and_the_umask(self):
        tree = self.tree(
            "file\tmain/roles/a/tasks/main.yml", "file\tmain/run.sh", "executable\tmain/run.sh"
        )
        for umask in (0o000, 0o077):
            with self.subTest(umask=oct(umask)):
                os.umask(umask)
                stage = self.stage(tree)
                self.assertEqual(mode(stage / "roles/a/tasks/main.yml"), 0o644)
                self.assertEqual(mode(stage / "run.sh"), 0o755)
                self.assertEqual(mode(stage / "roles/a"), 0o755)
                self.assertEqual(mode(stage), 0o755)

    def test_what_the_file_system_keeps_of_the_modes(self):
        chmod = Path.chmod
        tree = self.tree("file\tmain/a", "file\tmain/run.sh", "executable\tmain/run.sh")
        for changed, kept in [
            (lambda mode: 0o777 if mode & 0o111 else 0o666, Modes.EXECUTABLE),
            (lambda mode: 0o777, Modes.NONE),
            (lambda mode: 0o755 if mode & 0o111 else 0o644, Modes.ALL),
        ]:
            with mock.patch.object(
                Path, "chmod", lambda path, mode, by=changed: chmod(path, by(mode))
            ):
                found = tree.stage((self.root / "runfiles").joinpath, self.root / kept.name)
            self.assertIs(found, kept)

    def test_staging_twice_replaces_files(self):
        tree = self.tree("file\tmain/a")
        self.stage(tree)
        self.assertEqual((self.stage(tree) / "a").read_text(), "main/a")

    def test_a_directory_is_staged_with_its_files(self):
        tree = self.tree("file\tmain/made/a/b.txt")
        tree.files = ["main/made"]
        (self.root / "runfiles/main/made/none").mkdir()
        stage = self.stage(tree)
        self.assertEqual((stage / "made/a/b.txt").read_text(), "main/made/a/b.txt")
        self.assertEqual(mode(stage / "made/a/b.txt"), 0o644)
        self.assertEqual(mode(stage / "made/a"), 0o755)

    def test_links_in_a_directory_stay_in_it(self):
        tree = self.tree("file\tmain/pkg/made/a/b.txt")
        tree.files = ["main/pkg/made"]
        made = self.root / "runfiles/main/pkg/made"
        (made / "inner").symlink_to("a/b.txt")
        (made / "again").symlink_to("a")
        stage = self.stage(tree)
        self.assertEqual((stage / "pkg/made/inner").read_text(), "main/pkg/made/a/b.txt")
        self.assertEqual((stage / "pkg/made/again/b.txt").read_text(), "main/pkg/made/a/b.txt")

        # As a sandbox has it: a link to each file.
        sandbox = self.root / "sandbox"
        (sandbox / "main/pkg/made/a").mkdir(parents=True)
        for path in ("a/b.txt", "inner"):
            (sandbox / "main/pkg/made" / path).symlink_to(made / path)
        tree.stage(sandbox.joinpath, self.root / "again")
        self.assertEqual((self.root / "again/pkg/made/inner").read_text(), "main/pkg/made/a/b.txt")

        (self.root / "secret").write_text("not an input")
        for target, message in [
            (self.root / "secret", "is not in the directory"),
            ("../../../../secret", "is not in the directory"),
            (self.root, "is not in the directory"),
            (".", "a directory that it is in"),
            ("nothing", "doesn't exist"),
        ]:
            with self.subTest(target=target):
                (made / "link").symlink_to(target)
                (sandbox / "main/pkg/made/link").symlink_to(made / "link")
                for runfiles in (self.root / "runfiles", sandbox):
                    with self.assertRaisesRegex(TreeError, message):
                        tree.stage(runfiles.joinpath, self.root / "refused")
                (made / "link").unlink()
                (sandbox / "main/pkg/made/link").unlink()

    def test_files_of_other_repositories_are_apart(self):
        self.assertEqual(self.tree().staged_path("other+/a/b"), "external/other+/a/b")

    def test_a_root_can_be_in_another_repository(self):
        tree = self.tree("root\texternal/other+/col\tansible_collections/a/b")
        self.assertEqual(tree.staged_path("other+/col/x"), "ansible_collections/a/b/x")

    def test_roles_of_other_repositories_are_found_by_name(self):
        tree = self.tree("file\tother+/a/tasks/main.yml", "role\tb\texternal/other+/a")
        directory = tree.link_roles(self.stage(tree), self.root / "roles")
        self.assertEqual((directory / "b/tasks/main.yml").read_text(), "other+/a/tasks/main.yml")
        self.assertIsNone(self.tree().link_roles(self.root, self.root / "none"))
        with self.assertRaisesRegex(TreeError, "are both a role 'b'"):
            self.tree("role\tb\tx", "role\tb\ty")

    def test_the_nearest_root_moves_a_file(self):
        tree = self.tree("root\tcol\tansible_collections/a/b", "root\tcol/inner\tx")
        self.assertEqual(
            tree.staged_path("main/col/plugins/p.py"), "ansible_collections/a/b/plugins/p.py"
        )
        self.assertEqual(tree.staged_path("main/col/inner/p"), "x/p")
        self.assertEqual(tree.staged_path("main/column/p"), "column/p")

    def test_the_workspace_itself_can_be_a_root(self):
        tree = self.tree("root\t\tansible_collections/a/b")
        self.assertEqual(tree.staged_path("main/galaxy.yml"), "ansible_collections/a/b/galaxy.yml")

    def test_two_files_in_one_place_are_an_error(self):
        tree = self.tree("root\ta\tb", "file\tmain/a/x", "file\tmain/b/x")
        with self.assertRaisesRegex(TreeError, "main/a/x and main/b/x"):
            self.stage(tree)

    def test_an_unknown_entry_is_an_error(self):
        with self.assertRaisesRegex(TreeError, "unknown entry"):
            self.tree("other\tx")


if __name__ == "__main__":
    unittest.main()
