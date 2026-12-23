package ansible

import (
	"os"
	"path/filepath"
	"reflect"
	"testing"

	"github.com/bazelbuild/bazel-gazelle/rule"
)

func testTree(t *testing.T, files ...string) *tree {
	t.Helper()
	root := t.TempDir()
	for _, file := range files {
		path := filepath.Join(root, filepath.FromSlash(file))
		if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, nil, 0o644); err != nil {
			t.Fatal(err)
		}
	}
	return &tree{
		root: root, buildNames: []string{"BUILD.bazel"}, entries: map[string]entries{},
		packages: map[string]bool{"": true}, builds: map[string]*rule.File{},
	}
}

func TestLinks(t *testing.T) {
	tree := testTree(t, "real/a", "other/x")
	for link, target := range map[string]string{
		"linked": "real", "real/file": filepath.Join("..", "other", "x"), "real/up": "..", "real/gone": "nowhere", "bazel-out": "other",
	} {
		if err := os.Symlink(target, filepath.Join(tree.root, filepath.FromSlash(link))); err != nil {
			t.Skip(err)
		}
	}
	want := []string{"linked/a", "linked/file", "other/x", "real/a", "real/file"}
	if found := sorted(tree.below("", false)); !reflect.DeepEqual(found, want) {
		t.Errorf("found %q, not %q", found, want)
	}
}

func TestIgnoredDirectories(t *testing.T) {
	tree := testTree(t, "a/x", "a/b/x", "c/x")
	tree.ignored = []string{"a/b", "c"}
	if found := tree.below("", false); !reflect.DeepEqual(found, []string{"a/x"}) {
		t.Errorf("found %q", found)
	}
}

func TestBazelIgnore(t *testing.T) {
	root := t.TempDir()
	if found := bazelIgnored(root); len(found) > 0 {
		t.Errorf("found %q without a .bazelignore", found)
	}
	text := "# a comment\r\n\r\n  a/b/  \r\n./c\nd"
	if err := os.WriteFile(filepath.Join(root, ".bazelignore"), []byte(text), 0o644); err != nil {
		t.Fatal(err)
	}
	if found := bazelIgnored(root); !reflect.DeepEqual(found, []string{"a/b", "c", "d"}) {
		t.Errorf("found %q", found)
	}
}

func TestVisibility(t *testing.T) {
	for _, one := range []struct {
		allowed string
		from    string
		want    bool
	}{
		{"//visibility:public", "x", true},
		{"//visibility:private", "x", false},
		{"//visibility:private", "lib", true},
		{"//x:__pkg__", "x", true},
		{"//x:__pkg__", "x/y", false},
		{"@//x:__pkg__", "x", true},
		{"//x:__subpackages__", "x/y", true},
		{"//x:__subpackages__", "xy", false},
		{"//:__subpackages__", "x", true},
		{":__subpackages__", "lib/y", true},
		{":__pkg__", "x", false},
		{"//x:some_group", "y", true},
	} {
		if found := allows([]string{one.allowed}, "lib", one.from); found != one.want {
			t.Errorf("%s for //%s: %v", one.allowed, one.from, found)
		}
	}
}
