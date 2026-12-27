package ansible

import (
	"fmt"
	"strings"

	"github.com/bazelbuild/bazel-gazelle/config"
	"github.com/bazelbuild/bazel-gazelle/label"
	"github.com/bazelbuild/bazel-gazelle/resolve"
	"github.com/bazelbuild/bazel-gazelle/rule"
	bzl "github.com/bazelbuild/buildtools/build"
)

// indexed is a rule of this extension that others can depend on.
type indexed struct {
	kind string
	// prefix is the directory that the names of the targets of its files leave out.
	prefix   string
	playbook string
	rule     *rule.Rule
}

func key(pkg, name string) string { return pkg + ":" + name }

// Imports names what a rule has: the directory of a role, the files of the
// others, and the full names of collections and their roles.
func (l *ansibleLang) Imports(c *config.Config, r *rule.Rule, f *rule.File) []resolve.ImportSpec {
	found := []resolve.ImportSpec{}
	add := func(name string) {
		found = append(found, resolve.ImportSpec{Lang: languageName, Imp: name})
	}
	kind := kindOf(c, r.Kind())
	one := &indexed{kind: kind, prefix: f.Pkg, rule: r}
	switch kind {
	case roleKind:
		one.prefix = join(f.Pkg, r.AttrString("directory"))
		add(one.prefix + "/")
		if collection := r.AttrString("collection"); collection != "" {
			parts := strings.Split(one.prefix, "/")
			for i := len(parts) - 2; i >= 0; i-- {
				if parts[i] == "roles" {
					add(collection + "." + strings.Join(parts[i+1:], "."))
					break
				}
			}
		}
	case playbookKind, tasksKind, inventoryKind:
		if kind == playbookKind {
			one.playbook = playbookOf(f.Pkg, r)
		}
		listed := append(l.tree.expand(f.Pkg, r.Attr("srcs")), l.tree.expand(f.Pkg, r.Attr("vars"))...)
		for _, file := range below(f.Pkg, listed) {
			add(file)
		}
	case collectionKind:
		add(r.AttrString("namespace") + "." + r.AttrString("collection"))
	default:
		return nil
	}
	l.units[key(f.Pkg, r.Name())] = one
	l.noteTarget(f.Pkg, r, true)
	l.noteDefaults(f.Pkg, f.Rules)
	return found
}

// override is the label that a `# gazelle:resolve ansible` directive gives something.
func override(c *config.Config, name string) (label.Label, bool) {
	return resolve.FindRuleWithOverride(c, resolve.ImportSpec{Lang: languageName, Imp: name}, languageName)
}

// find looks something up in the import index.
func (l *ansibleLang) find(c *config.Config, ix *resolve.RuleIndex, name string) (label.Label, bool) {
	results := ix.FindRulesByImportWithConfig(c, resolve.ImportSpec{Lang: languageName, Imp: name}, languageName)
	best := -1
	for i, result := range results {
		if best < 0 || l.before(result.Label, results[best].Label) {
			best = i
		}
	}
	if best < 0 {
		return label.NoLabel, false
	}
	return results[best].Label, true
}

// before prefers a rule for shared content to one of the playbooks that also load it.
func (l *ansibleLang) before(a, b label.Label) bool {
	rank := func(one label.Label) int {
		if unit := l.units[key(one.Pkg, one.Name)]; unit != nil && unit.kind == playbookKind {
			return 1
		}
		return 0
	}
	if x, y := rank(a), rank(b); x != y {
		return x < y
	}
	return a.String() < b.String()
}

func short(to, from label.Label) string {
	if to.Repo == "" {
		to.Repo = from.Repo
	}
	return to.Rel(from.Repo, from.Pkg).String()
}

// needsMore says whether the target of a file of a rule needs anything besides the
// rule's own files. If so, it may need what reads the file. The Python libraries in
// `deps` don't count: only one with Ansible targets in its own `data` could need that.
func (l *ansibleLang) needsMore(to label.Label, file string) bool {
	name := key(to.Pkg, to.Name)
	unit := l.units[name]
	if unit == nil {
		return true
	}
	// The target of a playbook has the variables files that the rule lists, too.
	isOf := func(one string) bool { return one == file || unit.playbook == file }
	for _, attribute := range []string{"edges", "dynamic"} {
		value := unit.rule.Attr(attribute)
		if value == nil {
			continue
		}
		// This run writes the edges anew, apart from those to keep.
		isNew := attribute == "edges" && l.analyzed[name] != nil &&
			!rule.ShouldKeep(&bzl.StringExpr{Comments: *unit.rule.AttrComments(attribute)})
		dict, isRead := value.(*bzl.DictExpr)
		if !isRead {
			if isNew {
				continue
			}
			return true
		}
		for _, entry := range dict.List {
			text, ok := entry.Key.(*bzl.StringExpr)
			if !ok {
				return true
			}
			if isNew && !isKept(entry) {
				continue
			}
			one, _, _ := strings.Cut(text.Value, "::")
			if isOf(join(to.Pkg, one)) {
				return true
			}
		}
	}
	if data := unit.rule.Attr("data"); data != nil {
		if list, ok := data.(*bzl.ListExpr); !ok || len(list.List) > 0 {
			return true
		}
	}
	u := l.analyzed[name]
	if u == nil {
		return false
	}
	for one, needs := range u.found.Needs {
		if isOf(one) && len(needs) > 0 {
			return true
		}
	}
	for _, p := range u.found.Problems {
		if _, ok := l.generated(to, p.Candidates); ok && isOf(p.Path) {
			return true
		}
	}
	return unit.kind == playbookKind && len(u.extra) > 0
}

// isKept says whether `# keep` holds on to any of an entry of `edges`.
func isKept(entry *bzl.KeyValueExpr) bool {
	if rule.ShouldKeep(entry) || rule.ShouldKeep(entry.Key) || rule.ShouldKeep(entry.Value) {
		return true
	}
	list, _ := entry.Value.(*bzl.ListExpr)
	if list != nil {
		for _, one := range list.List {
			if rule.ShouldKeep(one) {
				return true
			}
		}
	}
	return false
}

// target is the label of one file of a rule.
func (l *ansibleLang) target(rule label.Label, file string) label.Label {
	unit := l.units[key(rule.Pkg, rule.Name)]
	if unit == nil || unit.playbook == file {
		return rule
	}
	rule.Name += "." + relative(unit.prefix, file)
	return rule
}

// owner is the rule that has a target for a file.
func (l *ansibleLang) owner(c *config.Config, ix *resolve.RuleIndex, file string) (label.Label, bool) {
	if to, ok := l.find(c, ix, file); ok {
		return to, true
	}
	pkg := l.tree.owner(file)
	for dir := parent(file); isBelow(dir+"/", pkg); dir = parent(dir) {
		if to, ok := l.find(c, ix, dir+"/"); ok && to.Pkg == pkg {
			return to, true
		}
		if dir == "" {
			break
		}
	}
	return label.NoLabel, false
}

// fileLabel is the label by which a unit reads a file.
// A file that refers to others needs a target that checks it. One that is only
// read as text is named as a plain file if that target needs more than the file,
// which may be the unit itself.
func (l *ansibleLang) fileLabel(
	c *config.Config, ix *resolve.RuleIndex, u *unit, from label.Label, file string, refers, isText bool,
) string {
	if to, ok := override(c, file); ok {
		return short(to, from)
	}
	if contains(u.files, file) {
		return relative(from.Pkg, file)
	}
	pkg := l.tree.owner(file)
	if to, ok := l.owner(c, ix, file); ok && !(isText && l.needsMore(to, file)) {
		l.see(u.settings, from, to)
		return short(l.target(to, file), from)
	}
	if refers && pkg != from.Pkg {
		name := relative(pkg, file)
		l.report(u.settings, problem{"error", file, fmt.Sprintf(
			"//%s reads this file, which refers to others, and no target checks those. Add `ansible_tasks(name = \"shared\", srcs = [%q])`"+
				" to %s", from.Pkg, name, buildFile(pkg))})
		// That target also settles who can use the file.
		quiet := *u.settings
		quiet.validate = "none"
		return l.plainLabel(&quiet, from, pkg, file)
	}
	return l.plainLabel(u.settings, from, pkg, file)
}

// plainLabel names a file that no rule of this extension has. If another package
// doesn't export it but has a filegroup with it, that is the way to it. A target
// that `from` can use goes before one that it can't, or that it may not be able to.
func (l *ansibleLang) plainLabel(s *settings, from label.Label, pkg, file string) string {
	name := relative(pkg, file)
	if pkg == from.Pkg {
		return name
	}
	to := label.New("", pkg, name)
	rules := []*rule.Rule{}
	if build := l.tree.build(pkg); build != nil {
		rules = build.Rules
	}
	rules = append(rules[:len(rules):len(rules)], l.others[pkg]...)
	defaults := l.defaults[pkg]
	if found := defaultVisibility(rules); found != nil {
		defaults = found
	}
	best, bestScore := label.NoLabel, 0
	consider := func(one label.Label, isVisible bool, size int) {
		// Exported files first, then the smallest group.
		score := size + 1
		if !isVisible {
			score += 1 << 30
		}
		if best == label.NoLabel || score < bestScore {
			best, bestScore = one, score
		}
	}
	isExported, mentioned := false, no
	// unread says that an `exports_files` may also have the file, and unreadAllows
	// whether all of those let `from` use it.
	unread, unreadAllows := false, yes
	// groups are the filegroups that may have it.
	groups := []func(){}
	for _, r := range rules {
		if defaults != nil {
			mentioned = max(mentioned, l.mentions(pkg, r, name))
		}
		switch r.Kind() {
		case "exports_files":
			values := r.Args()
			if srcs := r.Attr("srcs"); srcs != nil {
				values = []bzl.Expr{srcs}
			}
			if len(values) == 0 {
				continue
			}
			allowed := target{r, nil}.grants(pkg, from.Pkg)
			switch l.tree.names(pkg, values[0], name) {
			case yes:
				isExported = true
				consider(to, allowed != no, 0)
			case maybe:
				unread, unreadAllows = true, min(unreadAllows, allowed)
			}
		case "filegroup":
			srcs := r.Attr("srcs")
			files := l1(l.tree.expand(pkg, srcs))
			if !contains(files, name) {
				continue
			}
			group := func() {
				consider(label.New("", pkg, r.Name()), target{r, defaults}.isVisible(pkg, from.Pkg), len(files))
			}
			if l.tree.names(pkg, srcs, name) == yes {
				group()
			} else {
				groups = append(groups, group)
			}
		}
	}
	if unread && !isExported {
		// The visibility of the export goes before the default one, but only if it has the file.
		if min(unreadAllows, mentioned, grants(defaults, pkg, from.Pkg)) == yes {
			return to.String()
		}
		if best != label.NoLabel && bestScore < 1<<30 {
			return best.String()
		}
		if s.validate != "none" {
			if l.unread[file] == nil {
				l.unread[file] = map[string]bool{}
			}
			l.unread[file]["//"+from.Pkg] = true
		}
		return to.String()
	}
	for _, group := range groups {
		group()
	}
	// A default visibility is also that of the files that a rule names.
	if !isExported && mentioned != no {
		consider(to, allows(defaults, pkg, from.Pkg), 0)
	}
	if best == label.NoLabel {
		if s.validate != "none" {
			one, ok := l.unexported[file]
			if !ok {
				one = unexported{pkg: pkg, readers: map[string]bool{}}
			}
			one.readers["//"+from.Pkg] = true
			one.isError = one.isError || s.validate == "error"
			l.unexported[file] = one
		}
		return to.String()
	}
	if bestScore > 1<<30 {
		l.hide(s, from, best)
	}
	return best.String()
}

// generated is the label of a file that another rule makes, if it is one of these.
func (l *ansibleLang) generated(from label.Label, candidates []string) (string, bool) {
	for _, file := range candidates {
		pkg := l.tree.owner(file)
		if build := l.tree.build(pkg); build != nil {
			for _, r := range build.Rules {
				if name := relative(pkg, file); r.AttrString("out") == name || contains(r.AttrStrings("outs"), name) {
					return short(label.New("", pkg, name), from), true
				}
			}
		}
	}
	return "", false
}

func (l *ansibleLang) collectionLabel(c *config.Config, ix *resolve.RuleIndex, from label.Label, name string) string {
	if to, ok := l.find(c, ix, name); ok {
		l.see(settingsOf(c), from, to)
		return short(to, from)
	}
	return label.New(settingsOf(c).collectionsRepo, "", name).String()
}
