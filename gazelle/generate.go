package ansible

import (
	"fmt"
	"log"
	"path"
	"strings"

	"github.com/bazelbuild/bazel-gazelle/config"
	"github.com/bazelbuild/bazel-gazelle/language"
	"github.com/bazelbuild/bazel-gazelle/rule"
	bzl "github.com/bazelbuild/buildtools/build"
)

// unit is what one rule describes: a role, a playbook, task files or an inventory.
type unit struct {
	kind string
	pkg  string
	// role is the role's directory, if this is one.
	role   string
	isRole bool
	files  []string
	// vars are those of the files that hold variables.
	vars []string
	// anchors are the directories that variables hold.
	anchors map[string]string
	// python has the files whose imports the content needs.
	python []string
	// extra has files that nothing refers to, such as plugins beside a playbook.
	extra []string
	// deps has the collections that a collection depends on.
	deps     []string
	existing *rule.Rule
	settings *settings
	found    analysis
}

// analysis is what the resolver says about a unit.
type analysis struct {
	Needs    map[string][]need
	Problems []struct {
		Level, Where, Message, Path string
		Candidates                  []string
	}
	Anchors   []string
	RolesPath []string `json:"roles_path"`
	Programs  []string
}

// need is something that a file reads: a file, a role or a collection.
type need struct {
	File, Content string
	// Refers says that the file, read as Content, refers to others in turn.
	Refers     bool
	Collection string

	Role      string
	Directory *string
	// Names are the names to try if the role isn't a directory that Ansible finds by its path.
	Names    []string
	Places   []string
	Sections map[string]string
	Where    string
	Declare  string
}

// contentDirectories hold what the playbooks beside them share.
var contentDirectories = []string{"files", "handlers", "tasks", "templates", "vars"}

func (l *ansibleLang) GenerateRules(args language.GenerateArgs) language.GenerateResult {
	l.notePython(args.Config, args.Rel, args.OtherGen)
	s := settingsOf(args.Config)
	g := &generator{l: l, args: args, s: s}
	if s.enabled {
		switch {
		case s.role == "" && !g.isPartOfCollection():
			g.project()
		case s.role == args.Rel:
			g.role(args.Rel, g.roleRule(""))
		}
		g.lint()
	}
	if len(g.result.Gen) > 0 || len(args.OtherGen) > 0 {
		l.tree.packages[args.Rel] = true
	} else if g.isEmptied() {
		// What is here belongs to the package above again.
		l.tree.packages[args.Rel] = false
		l.emptied = append(l.emptied, args.File.Path)
	}
	l.others[args.Rel] = args.OtherGen
	return g.result
}

// isPartOfCollection says whether a package here would take playbooks away from
// a collection, which has them by their names.
func (g *generator) isPartOfCollection() bool {
	return g.s.collection != "" && g.args.File == nil && isBelow(g.args.Rel+"/", join(g.s.collectionDir, "playbooks"))
}

// remove deletes a rule that describes nothing any more.
func (g *generator) remove(r *rule.Rule) {
	r.Delete()
	g.removed++
	g.gone = append(g.gone, r)
}

// isEmptied says whether nothing is left of the BUILD file but loads of removed rules.
func (g *generator) isEmptied() bool {
	f := g.args.File
	if g.removed == 0 || g.args.Rel == "" || g.removed < len(f.Rules) || len(f.Directives) > 0 {
		return false
	}
	for _, load := range f.Loads {
		for _, symbol := range load.Symbols() {
			if _, ok := (*ansibleLang)(nil).Kinds()[symbol]; !ok {
				return false
			}
		}
	}
	// Gazelle keeps comments, and one of its own is a statement too.
	for _, statement := range f.File.Stmt {
		if _, ok := statement.(*bzl.LoadStmt); ok && len(statement.Comment().Before)+len(statement.Comment().Suffix) > 0 {
			return false
		}
	}
	return len(f.File.Stmt) == len(f.Loads)+len(f.Rules)
}

type generator struct {
	removed int
	gone    []*rule.Rule
	l       *ansibleLang
	args    language.GenerateArgs
	s       *settings
	result  language.GenerateResult
}

// kindOf is the kind that a rule's own kind stands for, if `map_kind` replaced it.
func kindOf(c *config.Config, kind string) string {
	for from, to := range c.KindMap {
		if to.KindName == kind {
			return from
		}
	}
	if from, ok := c.AliasMap[kind]; ok {
		return from
	}
	return kind
}

func (g *generator) existing(kind string) []*rule.Rule {
	found := []*rule.Rule{}
	if g.args.File != nil {
		for _, r := range g.args.File.Rules {
			if kindOf(g.args.Config, r.Kind()) == kind {
				found = append(found, r)
			}
		}
	}
	return found
}

// name is one that no rule of another kind has, or no rule at all if there is no kind.
func (g *generator) name(wanted, kind string) string {
	taken := map[string]bool{}
	if g.args.File != nil {
		for _, r := range g.args.File.Rules {
			if kindOf(g.args.Config, r.Kind()) != kind {
				taken[r.Name()] = true
			}
		}
	}
	for _, rules := range [][]*rule.Rule{g.args.OtherGen, g.result.Gen} {
		for _, r := range rules {
			taken[r.Name()] = true
		}
	}
	if taken[wanted] && kind != "" {
		wanted += "_" + strings.TrimPrefix(kind, "ansible_")
	}
	for base, n := wanted, 2; taken[wanted]; n++ {
		wanted = fmt.Sprintf("%s_%d", base, n)
	}
	return wanted
}

func (g *generator) add(r *rule.Rule, u *unit) {
	if u.existing == nil {
		if visibility := g.visibility(); visibility != nil {
			r.SetAttr("visibility", visibility)
		}
	}
	u.pkg, u.settings = g.args.Rel, g.s
	g.result.Gen = append(g.result.Gen, r)
	g.result.Imports = append(g.result.Imports, u)
	g.l.unresolved++
	g.l.analyzed[key(g.args.Rel, r.Name())] = u
	for _, needs := range u.found.Needs {
		for _, one := range needs {
			if one.Directory != nil {
				g.result.RelsToIndex = append(g.result.RelsToIndex, *one.Directory, g.l.tree.owner(*one.Directory+"/x"))
			} else if one.File != "" {
				g.result.RelsToIndex = append(g.result.RelsToIndex, g.l.tree.owner(one.File))
			}
		}
	}
	for _, file := range u.found.Programs {
		g.result.RelsToIndex = append(g.result.RelsToIndex, parent(file), g.l.tree.owner(file))
	}
	g.result.RelsToIndex = sorted(g.result.RelsToIndex)
}

func (g *generator) visibility() []string {
	if len(g.s.visibility) > 0 {
		return g.s.visibility
	}
	if g.args.File != nil && g.args.File.HasDefaultVisibility() {
		return nil
	}
	for _, r := range g.args.OtherGen {
		if r.Kind() == "package" && r.Attr("default_visibility") != nil {
			return nil
		}
	}
	if len(g.s.defaultVisibility) > 0 {
		return g.s.defaultVisibility
	}
	return []string{"//visibility:public"}
}

// Roles

// roleRule is the rule for the role in a directory below this package.
func (g *generator) roleRule(directory string) *rule.Rule {
	for _, r := range g.existing(roleKind) {
		if clean(r.AttrString("directory")) == directory {
			return r
		}
	}
	return nil
}

func (g *generator) role(dir string, old *rule.Rule) {
	l, rel := g.l, g.args.Rel
	if old == nil {
		// A rule of a package above may have the role already.
		if above := l.tree.owner(dir + "/x"); above != dir {
			if f := l.tree.build(above); f != nil {
				for _, r := range f.Rules {
					if kindOf(g.args.Config, r.Kind()) == roleKind && join(above, r.AttrString("directory")) == dir {
						return
					}
				}
			}
		}
	}
	for _, section := range []string{"tasks", "handlers", "defaults", "vars", "meta"} {
		for _, name := range l.packagesBelow(join(dir, section)) {
			l.report(g.s, problem{"error", name, fmt.Sprintf(
				"this package takes a part of the role %s away from its rule. Remove its BUILD file. For Python"+
					" files, `# gazelle:python_extension disabled` in a BUILD file above keeps Gazelle from writing it again", dir)})
		}
	}
	name := path.Base(dir)
	if old != nil {
		name = old.Name()
	} else {
		name = g.name(name, roleKind)
	}
	files := l.tree.below(dir, false)
	r := rule.NewRule(roleKind, name)
	excluded := []string{g.args.Config.DefaultBuildFileName()}
	if g.args.File != nil {
		excluded = []string{path.Base(strings.ReplaceAll(g.args.File.Path, "\\", "/"))}
	}
	u := &unit{kind: roleKind, isRole: true, role: dir, files: files, existing: old}
	for _, file := range files {
		if !strings.HasSuffix(file, ".py") {
			continue
		}
		if len(excluded) == 1 {
			excluded = append(excluded, "**/__pycache__/**")
		}
		if contains(l.server.Plugins, strings.Split(relative(dir, file), "/")[0]) {
			u.python = append(u.python, file)
		}
	}
	if old != nil {
		if listed := l.tree.expand(rel, old.Attr("srcs")); len(listed) > 0 {
			u.files = below(rel, listed)
		}
	}
	r.SetAttr("srcs", initial{rule.GlobValue{Patterns: []string{"**"}, Excludes: excluded}})
	if g.s.collection != "" {
		r.SetAttr("collection", g.s.collection)
	}
	base := ""
	if g.s.hasProject {
		base = g.s.project
	}
	g.analyze(u, base, g.s.hasProject)
	g.add(r, u)
}

func (l *ansibleLang) packagesBelow(dir string) []string {
	found := []string{}
	for _, name := range l.tree.read(dir).dirs {
		found = append(found, l.packagesBelow(join(dir, name))...)
	}
	if !l.tree.isDir(dir) {
		return nil
	}
	if l.tree.isPackage(dir) {
		found = append(found, dir)
	}
	return found
}

func below(pkg string, names []string) []string {
	found := []string{}
	for _, name := range names {
		if !isElsewhere(name) {
			found = append(found, join(pkg, strings.TrimPrefix(name, ":")))
		}
	}
	return found
}

// Everything else

func (g *generator) project() {
	l, rel := g.l, g.args.Rel
	files := l.tree.read(rel).files
	// What the rules that are here already have.
	owned := map[string]bool{}
	own := func(r *rule.Rule) []string {
		listed := below(rel, append(l.tree.expand(rel, r.Attr("srcs")), l.tree.expand(rel, r.Attr("vars"))...))
		for _, file := range listed {
			owned[file] = true
		}
		return listed
	}

	for _, old := range g.existing(roleKind) {
		dir := join(rel, old.AttrString("directory"))
		if dir != rel && !old.ShouldKeep() && l.tree.describe(dir).Role {
			g.role(dir, old)
		}
	}

	playbooks := []string{}
	rules := map[string]*rule.Rule{}
	for _, old := range g.existing(playbookKind) {
		listed := own(old)
		file := playbookOf(rel, old)
		switch {
		case file == "" || old.ShouldKeep() && !l.tree.isFile(file) || g.isMade(relative(rel, file)):
		case l.tree.isFile(file):
			rules[file] = old
		case len(listed) <= 1:
			g.remove(old)
		default:
			l.report(g.s, problem{"error", file, fmt.Sprintf(
				"the ansible_playbook %q of //%s names this playbook, which doesn't exist. Remove that rule, or name another in `playbook`",
				old.Name(), rel)})
		}
	}
	here := l.tree.describe(rel)
	for _, name := range files {
		file := join(rel, name)
		old := rules[file]
		if old != nil && contains(here.Others, name) {
			// It holds something else now, or always did.
			if old.ShouldKeep() {
				continue
			}
			if len(l.tree.expand(rel, old.Attr("srcs"))) <= 1 {
				g.remove(old)
				delete(owned, file)
				continue
			}
			l.report(g.s, problem{"error", file, fmt.Sprintf(
				"this isn't a playbook, but the ansible_playbook %q says so. Remove that rule, or make it an `ansible_tasks`", old.Name())})
			continue
		}
		if contains(here.Playbooks, name) || old != nil {
			playbooks = append(playbooks, file)
		}
	}
	hasConfig := here.Config != nil
	extra := []string{}
	for _, name := range l.server.Plugins {
		if contains(l.tree.read(rel).dirs, name) {
			extra = append(extra, content(l.tree.below(join(rel, name), true))...)
		}
	}
	if len(playbooks) > 0 || hasConfig {
		// It gets a BUILD file now, and has what the playbooks include.
		l.tree.packages[rel] = true
	}
	shared := map[string]bool{}
	for _, file := range playbooks {
		u := g.playbook(file, rules[file], hasConfig, extra)
		g.shares(u, shared)
	}
	if hasConfig {
		g.config(extra)
	}

	tasks := []*rule.Rule{}
	for _, old := range g.existing(tasksKind) {
		tasks = append(tasks, old)
		own(old)
	}
	for _, old := range g.existing(inventoryKind) {
		own(old)
	}
	if len(playbooks) > 0 {
		for _, name := range contentDirectories {
			if contains(l.tree.read(rel).dirs, name) && !l.tree.isPackage(join(rel, name)) {
				for _, file := range content(l.tree.below(join(rel, name), false)) {
					shared[file] = true
				}
			}
		}
	}
	for _, old := range tasks {
		if old.Name() != "shared" {
			g.tasks(old.Name(), below(rel, l.tree.expand(rel, old.Attr("srcs"))), old, shared)
		}
	}
	for file := range shared {
		if owned[file] && !ownedBy(rel, "shared", tasks, file, l.tree) {
			delete(shared, file)
		}
	}
	for _, old := range tasks {
		if old.Name() == "shared" {
			for _, file := range below(rel, l.tree.expand(rel, old.Attr("srcs"))) {
				if l.tree.isFile(file) {
					shared[file] = true
				}
			}
		}
	}
	if len(shared) > 0 {
		var old *rule.Rule
		for _, one := range tasks {
			if one.Name() == "shared" {
				old = one
			}
		}
		g.tasks(g.name("shared", tasksKind), nil, old, shared)
	} else {
		for _, one := range tasks {
			if one.Name() == "shared" && !one.ShouldKeep() {
				g.remove(one)
			}
		}
	}

	g.inventories()
	if here.Galaxy != nil && g.s.collection != "" && g.s.collectionDir == rel {
		g.collection()
	}
}

func ownedBy(rel, name string, rules []*rule.Rule, file string, t *tree) bool {
	for _, r := range rules {
		if r.Name() == name && contains(below(rel, t.expand(rel, r.Attr("srcs"))), file) {
			return true
		}
	}
	return false
}

// content leaves out what an editor, a system or an interpreter leaves behind.
func content(files []string) []string {
	found := []string{}
	for _, file := range files {
		name := path.Base(file)
		if name != ".DS_Store" && !strings.HasSuffix(name, ".pyc") && !strings.HasSuffix(name, "~") && !strings.HasSuffix(name, ".swp") {
			found = append(found, file)
		}
	}
	return found
}

// shares notes the files of this package that a unit reads as content of their own.
func (g *generator) shares(u *unit, shared map[string]bool) {
	for _, needs := range u.found.Needs {
		for _, one := range needs {
			if one.File == "" || one.Content == "" || one.Content == "playbook" || contains(u.files, one.File) {
				continue
			}
			if g.l.tree.owner(one.File) == g.args.Rel && !g.inRole(one.File) {
				shared[one.File] = true
			}
		}
	}
}

func (g *generator) inRole(file string) bool {
	for dir := parent(file); dir != "" && dir != g.args.Rel; dir = parent(dir) {
		if g.s.isForRoles(dir) && g.l.tree.describe(dir).Role {
			return true
		}
	}
	return false
}

// isMade says whether a name in this package is that of another rule, or of a file that one makes.
func (g *generator) isMade(name string) bool {
	made := func(rules []*rule.Rule) bool {
		for _, r := range rules {
			if r.Name() == name && kindOf(g.args.Config, r.Kind()) != playbookKind ||
				r.AttrString("out") == name || contains(r.AttrStrings("outs"), name) {
				return true
			}
		}
		return false
	}
	return made(g.args.OtherGen) || g.args.File != nil && made(g.args.File.Rules)
}

// playbookOf is the playbook that a rule describes.
func playbookOf(pkg string, r *rule.Rule) string {
	if name := r.AttrString("playbook"); name != "" && !isElsewhere(name) {
		return join(pkg, strings.TrimPrefix(name, ":"))
	}
	srcs := r.AttrStrings("srcs")
	for _, name := range srcs {
		if len(srcs) == 1 || name == r.Name()+".yml" || name == r.Name()+".yaml" {
			if isElsewhere(name) {
				return ""
			}
			return join(pkg, strings.TrimPrefix(name, ":"))
		}
	}
	return ""
}

func isElsewhere(name string) bool {
	return strings.HasPrefix(name, "//") || strings.HasPrefix(name, "@")
}

func (g *generator) playbook(file string, old *rule.Rule, hasConfig bool, extra []string) *unit {
	l, rel := g.l, g.args.Rel
	stem := strings.TrimSuffix(path.Base(file), path.Ext(file))
	var r *rule.Rule
	u := &unit{kind: playbookKind, files: []string{file}, existing: old}
	if old != nil {
		r = rule.NewRule(playbookKind, old.Name())
		r.SetAttr("srcs", initial{[]string{path.Base(file)}})
		u.files = unique(append(u.files, below(rel, l.tree.expand(rel, old.Attr("srcs")))...))
	} else {
		r = rule.NewRule(playbookKind, g.name(stem, playbookKind))
		r.SetAttr("srcs", initial{[]string{path.Base(file)}})
	}
	patterns, vars := g.variables(rel)
	if len(patterns) > 0 && (old == nil || old.Attr("vars") == nil) {
		r.SetAttr("vars", rule.GlobValue{Patterns: patterns})
	} else if old != nil {
		vars = below(rel, l.tree.expand(rel, old.Attr("vars")))
	}
	u.vars = vars
	u.files = unique(append(u.files, vars...))
	if !hasConfig {
		u.extra = extra
		u.python = pythonFiles(extra)
	}
	g.analyze(u, rel, true)
	g.add(r, u)
	return u
}

// variables are the patterns and the files of the variables beside a playbook or an inventory.
func (g *generator) variables(dir string) (patterns, files []string) {
	for _, name := range []string{"group_vars", "host_vars"} {
		if contains(g.l.tree.read(dir).dirs, name) {
			if found := g.l.tree.below(join(dir, name), false); len(found) > 0 {
				patterns = append(patterns, relative(g.args.Rel, join(dir, name))+"/**")
				files = append(files, found...)
			}
		}
	}
	return patterns, files
}

func pythonFiles(files []string) []string {
	found := []string{}
	for _, file := range files {
		if strings.HasSuffix(file, ".py") {
			found = append(found, file)
		}
	}
	return found
}

// tasks describes task files outside a role. It adds to `shared` what they include besides them.
func (g *generator) tasks(name string, files []string, old *rule.Rule, shared map[string]bool) {
	rel := g.args.Rel
	isShared := files == nil
	for {
		if isShared {
			files = sortedKeys(shared)
		}
		u := &unit{kind: tasksKind, files: files, existing: old}
		g.analyze(u, rel, g.s.hasProject)
		if g.s.hasProject {
			u.found.Anchors = unique(append(u.found.Anchors, "playbook_dir"))
		}
		before := len(shared)
		g.shares(u, shared)
		if isShared && len(shared) > before {
			continue
		}
		r := rule.NewRule(tasksKind, name)
		if isShared {
			names := []string{}
			for _, file := range files {
				names = append(names, relative(rel, file))
			}
			r.SetAttr("srcs", names)
		} else {
			r.SetAttr("srcs", initial{[]string{}})
		}
		g.add(r, u)
		return
	}
}

func (g *generator) config(extra []string) {
	rel := g.args.Rel
	var old *rule.Rule
	for _, r := range g.existing(configKind) {
		if strings.TrimPrefix(r.AttrString("src"), ":") == "ansible.cfg" {
			old = r
		}
	}
	name := ""
	if old != nil {
		name = old.Name()
	} else {
		name = g.name("config", configKind)
	}
	r := rule.NewRule(configKind, name)
	r.SetAttr("src", "ansible.cfg")
	u := &unit{kind: configKind, existing: old, extra: extra}
	for _, dir := range g.l.tree.describe(rel).Config.Plugins {
		if g.l.tree.isDir(dir) {
			u.extra = append(u.extra, content(g.l.tree.below(dir, true))...)
		}
	}
	u.extra = sorted(u.extra)
	u.python = pythonFiles(u.extra)
	g.add(r, u)
}

func (g *generator) collection() {
	l, rel := g.l, g.args.Rel
	namespace, name, _ := strings.Cut(g.s.collection, ".")
	var old *rule.Rule
	for _, r := range g.existing(collectionKind) {
		if clean(r.AttrString("directory")) == "" {
			old = r
		}
	}
	target := ""
	if old != nil {
		target = old.Name()
	} else {
		target = g.name(name, collectionKind)
	}
	r := rule.NewRule(collectionKind, target)
	excluded := []string{g.args.Config.DefaultBuildFileName(), "**/__pycache__/**"}
	if g.args.File != nil {
		excluded[0] = path.Base(strings.ReplaceAll(g.args.File.Path, "\\", "/"))
	}
	r.SetAttr("srcs", initial{rule.GlobValue{Patterns: []string{"**"}, Excludes: excluded}})
	r.SetAttr("namespace", namespace)
	r.SetAttr("collection", name)
	g.add(r, &unit{
		kind:     collectionKind,
		existing: old,
		deps:     l.tree.describe(rel).Galaxy.Dependencies,
	})
}

// Inventories

// inventories describes those below a project. Another package has its own.
func (g *generator) inventories() {
	rel := g.args.Rel
	isProject := g.s.hasProject && g.s.project == rel
	if isProject {
		for _, name := range g.l.tree.describe(rel).Hosts {
			g.inventory(rel, []string{name}, nil, nil)
		}
		g.inventoriesBelow(rel)
	} else if !g.s.hasProject || g.args.File != nil {
		if g.isInventory(rel) {
			g.wholeInventory(rel)
		}
		if g.args.File != nil {
			g.inventoriesBelow(rel)
		}
	}
	// Those that were written by hand, or whose files are gone.
	for _, old := range g.existing(inventoryKind) {
		done := false
		for _, r := range g.result.Gen {
			done = done || r.Name() == old.Name()
		}
		if done || old.ShouldKeep() {
			continue
		}
		files := []string{}
		for _, file := range below(rel, g.l.tree.expand(rel, old.Attr("srcs"))) {
			if g.l.tree.isFile(file) {
				files = append(files, relative(rel, file))
			}
		}
		if len(files) == 0 {
			g.remove(old)
			continue
		}
		vars := below(rel, g.l.tree.expand(rel, old.Attr("vars")))
		g.inventory(parent(join(rel, files[0])), files, nil, vars)
	}
}

func (g *generator) isInventory(dir string) bool {
	dirs, here := g.l.tree.read(dir).dirs, g.l.tree.describe(dir)
	hasVars := contains(dirs, "group_vars") || contains(dirs, "host_vars")
	if !hasVars && !g.s.hasProject || g.isProject(dir) {
		return false
	}
	return (hasVars || len(here.Hosts) > 0) && len(here.Inventory) > 0
}

func (g *generator) inventoriesBelow(dir string) {
	for _, name := range g.l.tree.read(dir).dirs {
		child := join(dir, name)
		if strings.HasPrefix(name, ".") || name == "group_vars" || name == "host_vars" || name == "roles" ||
			contains(contentDirectories, name) || contains(g.l.server.Plugins, name) || contains(g.s.rolesPath, child) ||
			g.l.tree.isPackage(child) || g.isProject(child) {
			continue
		}
		if g.isInventory(child) {
			g.wholeInventory(child)
		} else {
			g.inventoriesBelow(child)
		}
	}
}

func (g *generator) isProject(dir string) bool {
	here := g.l.tree.describe(dir)
	return here.Config != nil || len(here.Playbooks) > 0
}

func (g *generator) wholeInventory(dir string) {
	srcs := []string{}
	for _, name := range g.l.tree.describe(dir).Inventory {
		srcs = append(srcs, relative(g.args.Rel, join(dir, name)))
	}
	patterns, vars := g.variables(dir)
	g.inventory(dir, srcs, patterns, vars)
}

func (g *generator) inventory(dir string, srcs, patterns, vars []string) {
	rel := g.args.Rel
	name := strings.ReplaceAll(relative(rel, dir), "/", "_")
	if dir == rel {
		name = path.Base(rel)
		if g.s.hasProject && g.s.project == rel || rel == "" {
			name = strings.TrimSuffix(srcs[0], path.Ext(srcs[0]))
		}
	}
	var old *rule.Rule
	for _, r := range g.existing(inventoryKind) {
		if listed := l1(g.l.tree.expand(rel, r.Attr("srcs"))); len(listed) > 0 && contains(srcs, listed[0]) {
			old = r
		}
	}
	r := (*rule.Rule)(nil)
	if old != nil {
		r = rule.NewRule(inventoryKind, old.Name())
		// Someone may have left files out on purpose.
		r.SetAttr("srcs", initial{srcs})
		if old.Attr("vars") != nil {
			vars = below(rel, g.l.tree.expand(rel, old.Attr("vars")))
			patterns = nil
		}
		srcs = g.l.tree.expand(rel, old.Attr("srcs"))
	} else {
		r = rule.NewRule(inventoryKind, g.name(name, inventoryKind))
		r.SetAttr("srcs", initial{srcs})
	}
	if len(patterns) > 0 {
		r.SetAttr("vars", rule.GlobValue{Patterns: patterns})
	}
	u := &unit{kind: inventoryKind, vars: vars, existing: old}
	u.files = unique(append(below(rel, srcs), vars...))
	u.anchors = map[string]string{"inventory_dir": dir}
	g.analyze(u, "", false)
	known := []string{}
	for _, name := range u.found.Anchors {
		if name != "inventory_dir" { // The rule works it out.
			known = append(known, name)
		}
	}
	u.found.Anchors = known
	g.add(r, u)
}

func l1(list []string) []string {
	for i := range list {
		list[i] = strings.TrimPrefix(list[i], ":")
	}
	return list
}

// analyze asks the resolver what a unit reads.
func (g *generator) analyze(u *unit, playbookDir string, hasPlaybookDir bool) {
	anchors := map[string]string{}
	if hasPlaybookDir {
		anchors["playbook_dir"] = playbookDir
	}
	for name, dir := range g.s.anchors {
		if u.kind != playbookKind || name != "playbook_dir" {
			anchors[name] = dir
		}
	}
	for name, dir := range u.anchors {
		anchors[name] = dir
	}
	declared := map[string][]string{}
	rolesPath := append([]string{}, g.s.rolesPath...)
	if u.existing != nil {
		for name, dir := range dictStrings(u.existing.Attr("anchors")) {
			anchors[name] = dir
		}
		rolesPath = unique(append(rolesPath, u.existing.AttrStrings("roles_path")...))
		for _, attribute := range []string{"dynamic", "runtime_paths", "caller_supplied"} {
			for _, key := range dictKeys(u.existing.Attr(attribute)) {
				if g.args.Rel != "" {
					key = g.args.Rel + "/" + key
				}
				declared[attribute] = append(declared[attribute], key)
			}
		}
	}
	u.anchors = anchors
	request := map[string]any{
		"files":      u.files,
		"rule":       u.kind,
		"vars":       append([]string{}, u.vars...),
		"anchors":    anchors,
		"roles_path": rolesPath,
		"package":    g.args.Rel,
	}
	for attribute, keys := range declared {
		request[attribute] = keys
	}
	if u.isRole {
		request["role"] = u.role
	}
	if g.s.collection != "" {
		if u.isRole {
			request["collection"] = g.s.collection
		}
		request["collections"] = map[string]string{g.s.collection: g.s.collectionDir}
	}
	if err := g.l.server.call("analyze", request, &u.found); err != nil {
		log.Fatalf("%s: %v", path.Join(g.args.Rel, "BUILD"), err)
	}
	if u.found.Needs == nil {
		u.found.Needs = map[string][]need{}
	}
}
