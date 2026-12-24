package ansible

import (
	"fmt"
	"sort"
	"strings"

	"github.com/bazelbuild/bazel-gazelle/label"
	"github.com/bazelbuild/bazel-gazelle/rule"
	bzl "github.com/bazelbuild/buildtools/build"
)

// target is a rule that others may depend on.
type target struct {
	rule *rule.Rule
	// defaults is the default visibility of its package.
	defaults []string
}

// noteTarget remembers a rule. Its package's default may only be known later.
func (l *ansibleLang) noteTarget(pkg string, r *rule.Rule, isFinal bool) {
	if _, ok := l.targets[key(pkg, r.Name())]; !ok || isFinal {
		l.targets[key(pkg, r.Name())] = r
	}
}

func (l *ansibleLang) noteDefaults(pkg string, rules []*rule.Rule) {
	if found := defaultVisibility(rules); found != nil {
		l.defaults[pkg] = found
	}
}

func defaultVisibility(rules []*rule.Rule) []string {
	for _, r := range rules {
		if r.Kind() == "package" && r.Attr("default_visibility") != nil {
			return listed(r, "default_visibility")
		}
	}
	return nil
}

// listed is a list of labels, or one that says that nothing is known about it.
func listed(r *rule.Rule, attribute string) []string {
	return labels(r.Attr(attribute))
}

func labels(value bzl.Expr) []string {
	list, ok := value.(*bzl.ListExpr)
	if !ok || len(list.List) == 0 {
		return []string{"unknown"}
	}
	found := dictKeys(list)
	if len(found) < len(list.List) {
		found = append(found, "unknown")
	}
	return found
}

func (t target) isVisible(pkg, from string) bool { return t.grants(pkg, from) != no }

func (t target) grants(pkg, from string) answer {
	allowed := t.defaults
	if t.rule.Attr("visibility") != nil {
		allowed = listed(t.rule, "visibility")
	} else if t.rule.Kind() == "exports_files" {
		if args := t.rule.Args(); len(args) > 1 {
			allowed = labels(args[1])
		} else if allowed == nil {
			return yes
		}
	}
	return grants(allowed, pkg, from)
}

// allows says whether something with this visibility can be used in the package
// `from`. It gives what it can't read, such as a package group, the benefit of the doubt.
func allows(visibility []string, pkg, from string) bool { return grants(visibility, pkg, from) != no }

func grants(visibility []string, pkg, from string) answer {
	if pkg == from {
		return yes
	}
	found := no
	for _, one := range visibility {
		one = strings.TrimLeft(one, "@")
		dir, name, _ := strings.Cut(strings.TrimPrefix(one, "//"), ":")
		switch {
		case one == "//visibility:private":
		case one == "//visibility:public":
			return yes
		case !strings.HasPrefix(one, "//") && one != ":__subpackages__" && one != ":__pkg__":
			found = maybe
		case name == "__pkg__" || name == "__subpackages__":
			if one[0] == ':' {
				dir = pkg
			}
			if dir == from || name == "__subpackages__" && isBelow(from, dir) {
				return yes
			}
		default:
			found = maybe
		}
	}
	return found
}

// see notes a dependency that Bazel would refuse.
func (l *ansibleLang) see(s *settings, from, to label.Label) {
	if to.Repo != "" && to.Repo != from.Repo || s.validate == "none" {
		return
	}
	if one, ok := l.targets[key(to.Pkg, to.Name)]; ok && !(target{one, l.defaults[to.Pkg]}).isVisible(to.Pkg, from.Pkg) {
		l.hide(s, from, label.New("", to.Pkg, to.Name))
	}
}

func (l *ansibleLang) hide(s *settings, from, to label.Label) {
	if s.validate == "none" {
		return
	}
	name := to.String()
	if l.hidden[name] == nil {
		l.hidden[name] = map[string]bool{}
	}
	l.hidden[name]["//"+from.Pkg] = s.validate == "error"
}

// gather turns what was noted for many files or packages into one problem each.
func (l *ansibleLang) gather() {
	for _, name := range sortedKeys(l.hidden) {
		level := "warning"
		for _, isError := range l.hidden[name] {
			if isError {
				level, l.failed = "error", true
			}
		}
		text := fmt.Sprintf("%s: %s can't use this, because its `visibility` leaves that out", name, few(sortedKeys(l.hidden[name])))
		if to, err := label.Parse(name); err == nil {
			if r := l.targets[key(to.Pkg, to.Name)]; r != nil && strings.HasPrefix(r.Kind(), "py_") {
				text += fmt.Sprintf(". If the Python extension writes that rule, add `# gazelle:python_visibility %s:__pkg__` to %s or one above",
					sortedKeys(l.hidden[name])[0], buildFile(to.Pkg))
			}
		}
		l.problems[text] = problem{level: level}
	}
	type place struct{ pkg, dir string }
	files, levels := map[place][]string{}, map[place]string{}
	readers := map[place]map[string]bool{}
	for file, one := range l.unexported {
		pkg := one.pkg
		where := place{pkg, parent(file)}
		if one.isError {
			levels[where], l.failed = "error", true
		} else if levels[where] == "" {
			levels[where] = "warning"
		}
		files[where] = append(files[where], relative(pkg, file))
		if readers[where] == nil {
			readers[where] = map[string]bool{}
		}
		for reader := range one.readers {
			readers[where][reader] = true
		}
	}
	for where, names := range files {
		sort.Strings(names)
		text, visibility := "", "//visibility:public"
		if found := sortedKeys(readers[where]); len(found) == 1 {
			visibility = found[0] + ":__pkg__"
		}
		if len(names) == 1 {
			text = fmt.Sprintf("%s: other packages read this file, but its package doesn't export it. Add `exports_files([%q], visibility = [%q])` to %s",
				join(where.pkg, names[0]), names[0], visibility, buildFile(where.pkg))
		} else {
			glob := "*"
			if dir := relative(where.pkg, where.dir); where.dir != where.pkg {
				glob = dir + "/*"
			}
			text = fmt.Sprintf("%s: other packages read %s here, but the package doesn't export them. Add `filegroup(name = \"files\", srcs = glob([%q]),"+
				" visibility = [%q])` to %s",
				"//"+where.dir, few(names), glob, visibility, buildFile(where.pkg))
		}
		l.problems[text] = problem{level: levels[where]}
	}
	for _, file := range sortedKeys(l.unread) {
		text := fmt.Sprintf("%s: %s may not be able to use this file, because Gazelle can't work out what %s exports. Name the file"+
			" there in a list in `exports_files`, or in a `filegroup` that is visible to what reads it",
			file, few(sortedKeys(l.unread[file])), buildFile(l.tree.owner(file)))
		l.problems[text] = problem{level: "warning"}
	}
	l.unread = map[string]map[string]bool{}
	l.hidden, l.unexported = map[string]map[string]bool{}, map[string]unexported{}
}

func buildFile(pkg string) string {
	if pkg == "" {
		return "the BUILD file of the repository's root"
	}
	return "the BUILD file of //" + pkg
}

// few names the first of many.
func few(names []string) string {
	if len(names) > 4 {
		return fmt.Sprintf("%s and %d more", strings.Join(names[:3], ", "), len(names)-3)
	}
	return strings.Join(names, ", ")
}

// unexported is a file that other packages read but can't.
type unexported struct {
	pkg     string
	readers map[string]bool
	isError bool
}

// mentions says whether an attribute of a rule names a file, which gives the file
// the default visibility of its package. A value that can't be read might.
func (l *ansibleLang) mentions(pkg string, r *rule.Rule, name string) answer {
	mentioned := no
	for _, attribute := range r.AttrKeys() {
		if attribute == "visibility" {
			continue
		}
		value := r.Attr(attribute)
		switch l.tree.names(pkg, value, name) {
		case yes:
			return yes
		case no:
			continue
		}
		bzl.Walk(value, func(one bzl.Expr, _ []bzl.Expr) {
			switch one := one.(type) {
			case *bzl.StringExpr:
				if strings.TrimPrefix(one.Value, ":") == name {
					mentioned = maybe
				}
			case *bzl.Ident:
				if one.Name != "True" && one.Name != "False" && one.Name != "None" && one.Name != "glob" && !isArgument(value, one) {
					mentioned = maybe
				}
			}
		})
	}
	return mentioned
}

// isArgument says whether an identifier is the name of an argument, as in `glob(exclude = [])`.
func isArgument(value bzl.Expr, name *bzl.Ident) bool {
	found := false
	bzl.Walk(value, func(one bzl.Expr, _ []bzl.Expr) {
		if assign, ok := one.(*bzl.AssignExpr); ok && assign.LHS == bzl.Expr(name) {
			found = true
		}
	})
	return found
}
