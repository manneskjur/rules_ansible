package ansible

import (
	"log"
	"os"
	"path"
	"path/filepath"
	"regexp"
	"sort"
	"strings"

	"github.com/bazelbuild/bazel-gazelle/rule"
	bzl "github.com/bazelbuild/buildtools/build"
)

// tree reads the directories of the repository, each once.
type tree struct {
	root       string
	buildNames []string
	entries    map[string]entries
	// packages has the directories known to have a BUILD file, now or after this run.
	packages map[string]bool
	builds   map[string]*rule.File
	// ignored are the directories in .bazelignore.
	ignored []string
	server  *server
	known   map[string]*directory
}

type entries struct{ files, dirs []string }

// directory is what the resolver says about a directory. Nothing in this
// program judges by itself what a file is.
type directory struct {
	// Playbooks are the names of the playbooks, and Others those of YAML files that aren't any.
	Playbooks, Others []string
	Role              bool
	// Inventory has the files that Ansible reads if it is given the directory,
	// and Hosts those that are inventories by their names.
	Inventory, Hosts []string
	Config           *struct {
		RolesPath []string `json:"roles_path"`
		Plugins   []string
		Error     string
	}
	Galaxy *struct {
		Namespace, Name string
		Dependencies    []string
		Error           string
	}
}

func (t *tree) describe(dir string) *directory {
	found, ok := t.known[dir]
	if !ok {
		found = &directory{}
		if len(t.read(dir).files)+len(t.read(dir).dirs) > 0 {
			if err := t.server.call("directory", map[string]any{"path": dir}, found); err != nil {
				log.Fatalf("%s: %v", dir, err)
			}
		}
		t.known[dir] = found
	}
	return found
}

// skipped directories hold nothing that Ansible content means to name.
var skipped = map[string]bool{".git": true, "__pycache__": true}

func (t *tree) read(dir string) entries {
	if found, ok := t.entries[dir]; ok {
		return found
	}
	var found entries
	listed, _ := os.ReadDir(filepath.Join(t.root, filepath.FromSlash(dir)))
	for _, entry := range listed {
		name := entry.Name()
		isDir, isFile := entry.IsDir(), entry.Type().IsRegular()
		if entry.Type()&os.ModeSymlink != 0 {
			target := filepath.Join(t.root, filepath.FromSlash(dir), name)
			if info, err := os.Stat(target); err == nil {
				isFile = info.Mode().IsRegular()
				isDir = info.IsDir() && !(dir == "" && strings.HasPrefix(name, "bazel-")) && !holds(target, filepath.Dir(target))
			}
		}
		if contains(t.ignored, join(dir, name)) {
			continue
		}
		if isDir && !skipped[name] {
			found.dirs = append(found.dirs, name)
		} else if isFile {
			found.files = append(found.files, name)
		}
	}
	t.entries[dir] = found
	return found
}

// holds says whether a link leads to a directory that `dir` is in. Following it would never end.
func holds(link, dir string) bool {
	target, err := filepath.EvalSymlinks(link)
	if err != nil {
		return true
	}
	if dir, err = filepath.EvalSymlinks(dir); err != nil {
		return true
	}
	up, err := filepath.Rel(target, dir)
	return err == nil && up != ".." && !strings.HasPrefix(up, ".."+string(filepath.Separator))
}

func (t *tree) isBuildFile(name string) bool {
	for _, one := range t.buildNames {
		if name == one {
			return true
		}
	}
	return false
}

// isPackage says whether a directory has a BUILD file, or gets one.
func (t *tree) isPackage(dir string) bool {
	known, ok := t.packages[dir]
	if !ok {
		for _, name := range t.read(dir).files {
			known = known || t.isBuildFile(name)
		}
		t.packages[dir] = known
	}
	return known
}

// owner is the package that a file belongs to.
func (t *tree) owner(file string) string {
	dir := parent(file)
	for dir != "" && !t.isPackage(dir) {
		dir = parent(dir)
	}
	return dir
}

// build is the BUILD file of a package, which this run may not visit.
func (t *tree) build(pkg string) *rule.File {
	if file, ok := t.builds[pkg]; ok {
		return file
	}
	var found *rule.File
	for _, wanted := range t.buildNames {
		for _, name := range t.read(pkg).files {
			if name == wanted && found == nil {
				found, _ = rule.LoadFile(filepath.Join(t.root, filepath.FromSlash(pkg), name), pkg)
			}
		}
	}
	t.builds[pkg] = found
	return found
}

// below lists the files in a directory, without those of other packages.
func (t *tree) below(dir string, others bool) []string {
	found := []string{}
	here := t.read(dir)
	for _, name := range here.files {
		if !t.isBuildFile(name) {
			found = append(found, join(dir, name))
		}
	}
	for _, name := range here.dirs {
		if child := join(dir, name); others || !t.isPackage(child) {
			found = append(found, t.below(child, others)...)
		}
	}
	return found
}

func (t *tree) isFile(file string) bool {
	return contains(t.read(parent(file)).files, path.Base(file))
}

func (t *tree) isDir(dir string) bool {
	return dir == "" || contains(t.read(parent(dir)).dirs, path.Base(dir))
}

// expand lists the files that a list of strings or a glob names, below a package.
func (t *tree) expand(pkg string, value bzl.Expr) []string {
	switch value := value.(type) {
	case *bzl.BinaryExpr:
		return unique(append(t.expand(pkg, value.X), t.expand(pkg, value.Y)...))
	case *bzl.ListExpr:
		return dictKeys(value)
	case *bzl.CallExpr:
		glob, ok := rule.ParseGlobExpr(value)
		if !ok {
			return nil
		}
		include, exclude := globs(glob.Patterns), globs(glob.Excludes)
		found := []string{}
		for _, file := range t.below(pkg, false) {
			name := relative(pkg, file)
			if include.MatchString(name) && !(len(glob.Excludes) > 0 && exclude.MatchString(name)) {
				found = append(found, name)
			}
		}
		return found
	}
	return nil
}

// answer is what a BUILD file says about something, as far as Gazelle can read it.
type answer int

const (
	no answer = iota
	maybe
	yes
)

// names says whether a value names a file of its package. It is `maybe` for all that
// it doesn't know to be read in full.
func (t *tree) names(pkg string, value bzl.Expr, name string) answer {
	any := func(values ...bzl.Expr) answer {
		found := no
		for _, one := range values {
			found = max(found, t.names(pkg, one, name))
		}
		return found
	}
	switch value := value.(type) {
	case *bzl.StringExpr:
		if strings.TrimPrefix(value.Value, ":") == name {
			return yes
		}
		return no
	case *bzl.LiteralExpr:
		return no
	case *bzl.Ident:
		if value.Name == "True" || value.Name == "False" || value.Name == "None" {
			return no
		}
	case *bzl.ParenExpr:
		return any(value.X)
	case *bzl.ListExpr:
		return any(value.List...)
	case *bzl.TupleExpr:
		return any(value.List...)
	case *bzl.DictExpr:
		found := no
		for _, entry := range value.List {
			found = max(found, any(entry.Key, entry.Value))
		}
		return found
	case *bzl.BinaryExpr:
		_, isText := value.X.(*bzl.StringExpr)
		if value.Op == "+" && !isText {
			return any(value.X, value.Y)
		}
	case *bzl.CallExpr:
		if function, ok := value.X.(*bzl.Ident); ok && function.Name == "glob" {
			return globNames(value, name)
		}
	}
	return maybe
}

// globNames says whether a glob matches a file that is there.
func globNames(call *bzl.CallExpr, name string) answer {
	included, excluded := no, no
	for i, arg := range call.List {
		argument := ""
		if i < 2 {
			argument = []string{"include", "exclude"}[i]
		}
		if assign, ok := arg.(*bzl.AssignExpr); ok {
			argument, arg = "", assign.RHS
			if left, ok := assign.LHS.(*bzl.Ident); ok {
				argument = left.Name
			}
		} else if _, ok := arg.(*bzl.UnaryExpr); ok {
			return maybe // `*args` or `**kwargs`
		}
		switch argument {
		case "include":
			included = matches(arg, name)
		case "exclude":
			excluded = matches(arg, name)
		}
	}
	return min(included, yes-excluded)
}

// matches says whether any of a list of patterns matches a name.
func matches(value bzl.Expr, name string) answer {
	list, ok := value.(*bzl.ListExpr)
	if !ok {
		return maybe
	}
	found := no
	for _, one := range list.List {
		if pattern, ok := one.(*bzl.StringExpr); !ok {
			found = max(found, maybe)
		} else if globs([]string{pattern.Value}).MatchString(name) {
			return yes
		}
	}
	return found
}

// globs is the expression for any of some patterns of a Bazel glob.
func globs(patterns []string) *regexp.Regexp {
	all := []string{}
	for _, pattern := range patterns {
		parts := []string{}
		segments := strings.Split(pattern, "/")
		for i, segment := range segments {
			isLast := i == len(segments)-1
			switch {
			case segment == "**" && isLast:
				parts = append(parts, ".*")
			case segment == "**":
				parts = append(parts, "(?:[^/]+/)*")
			default:
				quoted := strings.ReplaceAll(regexp.QuoteMeta(segment), `\*`, "[^/]*")
				if !isLast {
					quoted += "/"
				}
				parts = append(parts, quoted)
			}
		}
		all = append(all, strings.Join(parts, ""))
	}
	return regexp.MustCompile("^(?:" + strings.Join(all, "|") + ")$")
}

func parent(name string) string { return clean(path.Dir(name)) }

func clean(dir string) string {
	if dir = path.Clean(dir); dir == "." {
		return ""
	}
	return dir
}

func join(dir, name string) string { return clean(path.Join(dir, name)) }

func relative(dir, file string) string {
	if dir == "" {
		return file
	}
	return strings.TrimPrefix(file, dir+"/")
}

func isBelow(file, dir string) bool { return dir == "" || strings.HasPrefix(file, dir+"/") }

func contains(list []string, one string) bool {
	for _, item := range list {
		if item == one {
			return true
		}
	}
	return false
}

func unique(list []string) []string {
	seen := map[string]bool{}
	found := []string{}
	for _, item := range list {
		if !seen[item] {
			seen[item] = true
			found = append(found, item)
		}
	}
	return found
}

func sorted(list []string) []string {
	list = unique(list)
	sort.Strings(list)
	return list
}
