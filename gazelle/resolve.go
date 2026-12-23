package ansible

import (
	"fmt"
	"log"
	"path"
	"strings"

	"github.com/bazelbuild/bazel-gazelle/config"
	"github.com/bazelbuild/bazel-gazelle/label"
	"github.com/bazelbuild/bazel-gazelle/repo"
	"github.com/bazelbuild/bazel-gazelle/resolve"
	"github.com/bazelbuild/bazel-gazelle/rule"
)

func (l *ansibleLang) Resolve(
	c *config.Config, ix *resolve.RuleIndex, _ *repo.RemoteCache, r *rule.Rule, imports interface{}, from label.Label,
) {
	u, ok := imports.(*unit)
	if !ok {
		return
	}
	defer func() {
		if l.unresolved--; l.unresolved == 0 {
			l.finish()
		}
	}()
	set := func(name string, value any, isEmpty bool) {
		if !isEmpty || u.existing != nil && u.existing.Attr(name) != nil {
			r.SetAttr(name, value)
		}
	}
	if u.kind == collectionKind {
		deps := []string{}
		for _, name := range u.deps {
			deps = append(deps, l.collectionLabel(c, ix, from, name))
		}
		set("deps", listValue{items: deps}, len(deps) == 0)
		return
	}

	edges := edgesValue{}
	for _, file := range sortedKeys(u.found.Needs) {
		labels := []string{}
		texts := []need{}
		for _, one := range u.found.Needs[file] {
			if one.File != "" && one.Content == "" {
				texts = append(texts, one)
				continue
			}
			labels = append(labels, l.labels(c, ix, u, from, one)...)
		}
		for _, one := range texts {
			// The target that checks a file also has it for what reads it as text.
			if to, ok := l.owner(c, ix, one.File); ok && contains(labels, short(l.target(to, one.File), from)) {
				continue
			}
			labels = append(labels, l.labels(c, ix, u, from, one)...)
		}
		if labels = sorted(labels); len(labels) > 0 {
			edges[relative(from.Pkg, file)] = labels
		}
	}
	for _, p := range u.found.Problems {
		if to, ok := l.generated(from, p.Candidates); ok {
			file := relative(from.Pkg, p.Path)
			edges[file] = sorted(append(edges[file], to))
			continue
		}
		l.report(u.settings, problem{p.Level, p.Where, p.Message})
	}

	needed, isWhole := l.pythonDeps(c, ix, u, from)
	deps := listValue{needed, !isWhole}
	if u.kind != inventoryKind {
		set("deps", deps, len(needed) == 0)
	}
	extra := []string{}
	for _, file := range u.extra {
		extra = append(extra, l.fileLabel(c, ix, u, from, file, false, false))
	}
	if u.kind == configKind {
		set("plugins", listValue{items: sorted(extra)}, len(extra) == 0)
		return
	}
	set("edges", edges, len(edges) == 0)
	if u.kind == playbookKind {
		// Nothing says why someone put something there, so it stays.
		set("data", listValue{sorted(extra), true}, len(extra) == 0)
	}
	anchors := mapValue{}
	for _, name := range u.found.Anchors {
		if u.kind != playbookKind || name != "playbook_dir" {
			anchors[name] = u.anchors[name]
		}
	}
	set("anchors", anchors, len(anchors) == 0)
	if u.kind != inventoryKind {
		set("roles_path", listValue{u.found.RolesPath, true}, len(u.found.RolesPath) == 0)
	}
}

func (l *ansibleLang) labels(
	c *config.Config, ix *resolve.RuleIndex, u *unit, from label.Label, one need,
) []string {
	switch {
	case one.File != "":
		return []string{l.fileLabel(c, ix, u, from, one.File, one.Refers, one.Content == "")}
	case one.Collection != "":
		return []string{l.collectionLabel(c, ix, from, one.Collection)}
	}
	return l.roleLabels(c, ix, u, from, one)
}

// roleLabels names what a task or a play needs of a role that it runs.
func (l *ansibleLang) roleLabels(
	c *config.Config, ix *resolve.RuleIndex, u *unit, from label.Label, one need,
) []string {
	to, isKnown := override(c, one.Role)
	if !isKnown && one.Directory != nil {
		if to, isKnown = l.find(c, ix, *one.Directory+"/"); !isKnown {
			l.report(u.settings, problem{"error", one.Where, fmt.Sprintf(
				"runs the role %s, but no rule has its directory, %s. If that is a role, name the directory it is in with"+
					" `# gazelle:%s` in the BUILD file of the repository's root", one.Role, *one.Directory, rolesPathDirective)})
			return nil
		}
	}
	for _, name := range one.Names {
		if !isKnown {
			to, isKnown = l.find(c, ix, name)
		}
	}
	if !isKnown {
		// The last names are in the collections of the play, all of which may be fetched ones.
		for _, name := range one.Names {
			if parts := strings.Split(name, "."); len(parts) > 2 {
				return []string{l.collectionLabel(c, ix, from, parts[0]+"."+parts[1])}
			}
		}
		l.report(u.settings, problem{"error", one.Where, fmt.Sprintf(
			"runs the role %s, which doesn't exist at %s. If another module has it, add `# gazelle:resolve ansible %s <label>`"+
				" to a BUILD file, or else declare %q in `runtime_paths`",
			one.Role, strings.Join(one.Places, ", "), one.Role, one.Declare)})
		return nil
	}

	l.see(u.settings, from, to)
	unit := l.units[key(to.Pkg, to.Name)]
	named := func(suffix string) string {
		part := to
		part.Name += "." + suffix
		return short(part, from)
	}
	found := []string{}
	if name := one.Sections["tasks"]; name == "" || name == "main" {
		found = append(found, short(to, from))
	} else {
		found = append(found, named("context"))
	}
	for _, section := range sortedKeys(one.Sections) {
		name := one.Sections[section]
		if name == "main" || name == "" {
			continue
		}
		if unit == nil || to.Repo != from.Repo && to.Repo != "" {
			if path.Ext(name) == "" {
				name += ".yml"
			}
			found = append(found, named(section+"/"+name))
			continue
		}
		var answer struct{ Files []string }
		if err := l.server.call("section", map[string]any{"role": unit.prefix, "section": section, "name": name}, &answer); err != nil {
			log.Fatalf("%s: %v", from, err)
		}
		files := answer.Files
		if len(files) == 0 {
			l.report(u.settings, problem{"error", one.Where, fmt.Sprintf(
				"runs %s/%s of the role %s, which doesn't exist at %s", section, name, one.Role, join(unit.prefix, section+"/"+name))})
		}
		for _, file := range files {
			if contains(u.files, file) {
				found = append(found, relative(from.Pkg, file))
			} else {
				found = append(found, short(l.target(to, file), from))
			}
		}
	}
	return found
}

// Python

type pythonRule struct {
	// labels has several if as many rules claim the file.
	labels []label.Label
	rank   int
}

type fileImports struct {
	Error   string
	Imports []struct {
		Name     string
		Optional bool
	}
}

// notePython remembers which Python rules have which files.
func (l *ansibleLang) notePython(c *config.Config, pkg string, rules []*rule.Rule) {
	l.noteDefaults(pkg, rules)
	for _, r := range rules {
		rank := 0
		switch kind := kindOf(c, r.Kind()); {
		case strings.HasSuffix(kind, "py_library"):
			rank = 1
		case strings.HasSuffix(kind, "py_binary"):
			rank = 2
		default:
			continue
		}
		own := label.New("", pkg, r.Name())
		// The rule that is there already keeps its visibility.
		l.noteTarget(pkg, r, false)
		l.ranks[key(pkg, r.Name())] = rank
		for _, src := range l.tree.expand(pkg, r.Attr("srcs")) {
			to, err := label.Parse(src)
			if err != nil {
				continue
			}
			to = to.Abs("", pkg)
			file := join(to.Pkg, to.Name)
			old, ok := l.python[file]
			switch {
			case !ok || rank < old.rank:
				l.python[file] = pythonRule{[]label.Label{own}, rank}
			case rank == old.rank && !hasLabel(old.labels, own):
				l.python[file] = pythonRule{append(old.labels, own), rank}
			}
		}
	}
}

func hasLabel(list []label.Label, one label.Label) bool {
	for _, item := range list {
		if item == one {
			return true
		}
	}
	return false
}

// choose takes the only one of several labels, or asks for a directive.
func (l *ansibleLang) choose(c *config.Config, u *unit, where, what string, labels []label.Label) label.Label {
	if to, ok := resolve.FindRuleWithOverride(c, resolve.ImportSpec{Lang: "py", Imp: what}, "py"); ok {
		return to
	}
	names := []string{}
	for _, one := range labels {
		names = append(names, one.String())
	}
	if names = sorted(names); len(names) > 1 {
		l.report(u.settings, problem{"error", where, fmt.Sprintf(
			"%s is in %s. Add `# gazelle:resolve py %s <label>` to a BUILD file with the one to use", what, strings.Join(names, " and in "), what)})
	}
	for _, one := range labels {
		if one.String() == names[0] {
			return one
		}
	}
	return label.NoLabel
}

// pythonDeps are the libraries that a unit's plugins and programs import, and
// whether those are all.
func (l *ansibleLang) pythonDeps(c *config.Config, ix *resolve.RuleIndex, u *unit, from label.Label) ([]string, bool) {
	files := sorted(append(append([]string{}, u.python...), u.found.Programs...))
	found, isWhole := []string{}, true
	add := func(to label.Label) {
		l.see(u.settings, from, to)
		found = append(found, short(to, from))
	}
	unowned := []string{}
	for _, file := range files {
		l.visitPython(c, file)
		if owner, ok := l.python[file]; ok {
			add(l.choose(c, u, file, file, owner.labels))
		} else if _, ok := l.imports[file]; !ok {
			unowned = append(unowned, file)
		}
	}
	if len(unowned) > 0 {
		if err := l.server.call("imports", map[string]any{"files": unowned}, &l.imports); err != nil {
			log.Fatalf("%s: %v", from, err)
		}
	}
	for _, file := range files {
		if _, ok := l.python[file]; ok {
			continue
		}
		if failure := l.imports[file].Error; failure != "" {
			isWhole = false
			l.report(u.settings, problem{"error", file, "Python can't read it: " + failure})
		}
		for _, one := range l.imports[file].Imports {
			module, labels, ok := l.findPython(c, ix, file, one.Name)
			if len(labels) > 0 {
				add(l.choose(c, u, file, module, labels))
			} else if !ok && !one.Optional {
				isWhole = false
				top, _, _ := strings.Cut(one.Name, ".")
				l.report(u.settings, problem{"error", file, fmt.Sprintf(
					"imports %s, and no rule is known to have it. Add `# gazelle:resolve py %s <label>` to a BUILD file, or"+
						" `# gazelle:ignore %s` to the Python file if only the target host has it", top, top, top)})
			}
		}
	}
	return sorted(found), isWhole
}

// visitPython reads the BUILD file of a program that this run doesn't visit.
func (l *ansibleLang) visitPython(c *config.Config, file string) {
	pkg := l.tree.owner(file)
	if _, ok := l.tree.builds[pkg]; !ok {
		if build := l.tree.build(pkg); build != nil {
			l.notePython(c, pkg, build.Rules)
		}
	}
}

// findPython looks for the rules that have a module or, failing that, a package
// that it is in. None are needed for a module beside the file that imports it.
func (l *ansibleLang) findPython(c *config.Config, ix *resolve.RuleIndex, file, name string) (string, []label.Label, bool) {
	for name != "" {
		spec := resolve.ImportSpec{Lang: "py", Imp: name}
		if to, ok := resolve.FindRuleWithOverride(c, spec, "py"); ok {
			return name, []label.Label{to}, true
		}
		// A library goes before a program with the same module.
		labels, best := []label.Label{}, 0
		for _, result := range ix.FindRulesByImportWithConfig(c, spec, "py") {
			rank := l.ranks[key(result.Label.Pkg, result.Label.Name)]
			if len(labels) == 0 || rank < best {
				labels, best = nil, rank
			}
			if rank == best && !hasLabel(labels, result.Label) {
				labels = append(labels, result.Label)
			}
		}
		if len(labels) > 0 {
			return name, labels, true
		}
		local := strings.ReplaceAll(name, ".", "/")
		for _, module := range []string{local + ".py", local + "/__init__.py"} {
			// Beside the file, or below the repository's root.
			if near := join(parent(file), module); l.tree.isFile(near) {
				l.visitPython(c, near)
				return name, l.python[near].labels, true
			}
			if l.tree.isFile(module) {
				l.visitPython(c, module)
				if owner, ok := l.python[module]; ok {
					return name, owner.labels, true
				}
			}
		}
		name = name[:max(strings.LastIndex(name, "."), 0)]
	}
	return "", nil, false
}
