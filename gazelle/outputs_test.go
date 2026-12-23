package ansible_test

import (
	"flag"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"

	"github.com/bazelbuild/rules_go/go/runfiles"
)

// TestOutputs checks what gazelle_generation_test doesn't: that each BUILD file
// that a run writes has a golden file, and that a second run changes nothing.
func TestOutputs(t *testing.T) {
	binary, err := runfiles.Rlocation(flag.Arg(0))
	if err != nil {
		t.Fatal(err)
	}
	tree, err := runfiles.New()
	if err != nil {
		t.Fatal(err)
	}
	cases := map[string]map[string]string{}
	err = fs.WalkDir(tree, ".", func(name string, entry fs.DirEntry, err error) error {
		_, below, ok := strings.Cut(filepath.ToSlash(name), "_main/testdata/")
		if err != nil || !ok || entry.IsDir() {
			return err
		}
		text, err := fs.ReadFile(tree, name)
		if err != nil {
			return err
		}
		test, file, _ := strings.Cut(below, "/")
		if cases[test] == nil {
			cases[test] = map[string]string{}
		}
		cases[test][file] = string(text)
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
	for _, name := range flag.Args()[1:] {
		files := cases[name]
		if len(files) == 0 {
			t.Fatalf("no files for %s", name)
		}
		t.Run(name, func(t *testing.T) {
			root := t.TempDir()
			for file, text := range files {
				if strings.HasPrefix(file, "expected") || strings.HasSuffix(file, ".out") {
					continue
				}
				write(t, filepath.Join(root, filepath.FromSlash(strings.Replace(file, "BUILD.in", "BUILD.bazel", 1))), text)
			}
			_, fails := files["expectedExitCode.txt"]
			run(t, binary, root, fails)
			first := builds(t, root)
			for file := range first {
				if _, ok := files[strings.Replace(file, "BUILD.bazel", "BUILD.out", 1)]; !ok {
					t.Errorf("%s has no golden file:\n%s", file, first[file])
				}
			}
			for file := range files {
				if name, ok := strings.CutSuffix(file, "BUILD.in"); ok {
					_, isWanted := files[name+"BUILD.out"]
					if _, isThere := first[name+"BUILD.bazel"]; isThere != isWanted {
						t.Errorf("%sBUILD.bazel: is there: %v, has a golden file: %v", name, isThere, isWanted)
					}
				}
			}
			run(t, binary, root, fails)
			for file, text := range builds(t, root) {
				if text != first[file] {
					t.Errorf("a second run changes %s:\n%s", file, text)
				}
			}
		})
	}
}

func write(t *testing.T, path, text string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(text), 0o644); err != nil {
		t.Fatal(err)
	}
}

func run(t *testing.T, binary, root string, fails bool) {
	t.Helper()
	command := exec.Command(binary, "-repo_root", root, root)
	command.Dir = root
	command.Env = append(os.Environ(), "BUILD_WORKSPACE_DIRECTORY="+root)
	if output, err := command.CombinedOutput(); (err != nil) != fails {
		t.Fatalf("%v\n%s", err, output)
	}
}

func builds(t *testing.T, root string) map[string]string {
	t.Helper()
	found := map[string]string{}
	err := filepath.WalkDir(root, func(path string, entry fs.DirEntry, err error) error {
		if err == nil && entry.Name() == "BUILD.bazel" {
			text, err := os.ReadFile(path)
			if err != nil {
				return err
			}
			name, _ := filepath.Rel(root, path)
			found[filepath.ToSlash(name)] = string(text)
		}
		return err
	})
	if err != nil {
		t.Fatal(err)
	}
	return found
}
