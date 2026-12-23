package ansible

import (
	"fmt"
	"sort"
	"strings"

	"github.com/bazelbuild/bazel-gazelle/label"
	"github.com/bazelbuild/bazel-gazelle/rule"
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
	if found := dictKeys(r.Attr(attribute)); len(found) > 0 {
		return found
	}
	return []string{"unknown"}
}

func (t target) isVisible(pkg, from string) bool {
	allowed := t.defaults
	if t.rule.Attr("visibility") != nil {
		allowed = listed(t.rule, "visibility")
	} else if t.rule.Kind() == "exports_files" && allowed == nil {
		return true
	}
	return allows(allowed, pkg, from)
}

// allows says whether something with this visibility can be used in the package
// `from`. It gives what it can't read, such as a package group, the benefit of the doubt.
func allows(visibility []string, pkg, from string) bool {
	if pkg == from {
		return true
	}
	for _, one := range visibility {
		one = strings.TrimLeft(one, "@")
		dir, name, _ := strings.Cut(strings.TrimPrefix(one, "//"), ":")
		switch {
		case one == "//visibility:private":
		case !strings.HasPrefix(one, "//") && one != ":__subpackages__" && one != ":__pkg__", one == "//visibility:public":
			return true
		case name == "__pkg__" || name == "__subpackages__":
			if one[0] == ':' {
				dir = pkg
			}
			if dir == from || name == "__subpackages__" && isBelow(from, dir) {
				return true
			}
		default:
			return true
		}
	}
	return false
}

// see notes a dependency that Bazel would refuse.
func (l *ansibleLang) see(s *settings, from, to label.Label) {
	if to.Repo != "" && to.Repo != from.Repo || s.validate == "none" {
		return
	}
	if one, ok := l.targets[key(to.Pkg, to.Name)]; ok && !(target{one, l.defaults[to.Pkg]}).isVisible(to.Pkg, from.Pkg) {
		l.hide(from, label.New("", to.Pkg, to.Name))
	}
}

func (l *ansibleLang) hide(from, to label.Label) {
	name := to.String()
	if l.hidden[name] == nil {
		l.hidden[name] = map[string]bool{}
	}
	l.hidden[name]["//"+from.Pkg] = true
}

// gather turns what was noted for many files or packages into one problem each.
func (l *ansibleLang) gather() {
	for _, name := range sortedKeys(l.hidden) {
		l.problems[fmt.Sprintf("%s: %s can't use this, because its `visibility` leaves that out", name, few(sortedKeys(l.hidden[name])))] =
			problem{level: "warning"}
	}
	type place struct{ pkg, dir string }
	files := map[place][]string{}
	for file, pkg := range l.unexported {
		where := place{pkg, parent(file)}
		files[where] = append(files[where], relative(pkg, file))
	}
	for where, names := range files {
		sort.Strings(names)
		text := ""
		if len(names) == 1 {
			text = fmt.Sprintf("%s: other packages read this file, but its package doesn't export it. Add `exports_files([%q])` to the BUILD file of //%s",
				join(where.pkg, names[0]), names[0], where.pkg)
		} else {
			glob := "*"
			if dir := relative(where.pkg, where.dir); where.dir != where.pkg {
				glob = dir + "/*"
			}
			text = fmt.Sprintf("%s: other packages read %s here, but the package doesn't export them. Add `filegroup(name = \"files\", srcs = glob([%q]),"+
				" visibility = [\"//visibility:public\"])` to the BUILD file of //%s",
				"//"+where.dir, few(names), glob, where.pkg)
		}
		l.problems[text] = problem{level: "warning"}
	}
	l.hidden, l.unexported = map[string]map[string]bool{}, map[string]string{}
}

// few names the first of many.
func few(names []string) string {
	if len(names) > 4 {
		return fmt.Sprintf("%s and %d more", strings.Join(names[:3], ", "), len(names)-3)
	}
	return strings.Join(names, ", ")
}
