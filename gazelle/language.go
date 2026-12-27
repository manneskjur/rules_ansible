// Package ansible is a Gazelle extension that writes BUILD files for Ansible
// roles, playbooks, inventories, collections and configurations.
package ansible

import (
	"bufio"
	"context"
	"fmt"
	"log"
	"os"
	"path/filepath"
	"sort"
	"strings"

	"github.com/bazelbuild/bazel-gazelle/config"
	"github.com/bazelbuild/bazel-gazelle/language"
	"github.com/bazelbuild/bazel-gazelle/rule"
)

const languageName = "ansible"

const (
	roleKind       = "ansible_role"
	playbookKind   = "ansible_playbook"
	tasksKind      = "ansible_tasks"
	inventoryKind  = "ansible_inventory"
	collectionKind = "ansible_collection"
	configKind     = "ansible_config"
	lintKind       = "ansible_lint_test"
	// lintConfigKind is written by hand.
	lintConfigKind = "ansible_lint_config"
)

type ansibleLang struct {
	language.BaseLang
	language.BaseLifecycleManager

	tree   *tree
	server *server
	// units has the rules of this extension by their labels.
	units map[string]*indexed
	// analyzed has those that this run writes, by their labels.
	analyzed map[string]*unit
	// python has the Python rule that owns each file.
	python  map[string]pythonRule
	imports map[string]fileImports
	// ranks has 1 for each Python library and 2 for each program.
	ranks map[string]int
	// targets has the rules whose visibility is known, by their labels.
	targets map[string]*rule.Rule
	// defaults has the default visibility of packages.
	defaults map[string][]string
	// hidden has the packages that use a target without being allowed to.
	hidden map[string]map[string]bool
	// unexported has the packages of files that others read but that they don't export.
	unexported map[string]unexported
	// unread has the packages that read a file whose package has exports that can't be read.
	unread map[string]map[string]bool
	// others has the rules that the extensions before this one wrote, by package.
	others map[string][]*rule.Rule
	// emptied are the BUILD files that have nothing left.
	emptied  []string
	problems map[string]problem
	// failed stops the run before it writes anything.
	failed bool
	// unresolved counts the rules that Resolve hasn't seen yet.
	unresolved int
}

// NewLanguage is what gazelle_binary calls.
func NewLanguage() language.Language {
	return &ansibleLang{
		units:    map[string]*indexed{},
		analyzed: map[string]*unit{},
		python:   map[string]pythonRule{},
		imports:  map[string]fileImports{},

		ranks:      map[string]int{},
		targets:    map[string]*rule.Rule{},
		defaults:   map[string][]string{},
		hidden:     map[string]map[string]bool{},
		unexported: map[string]unexported{},
		unread:     map[string]map[string]bool{},
		others:     map[string][]*rule.Rule{},
		problems:   map[string]problem{},
	}
}

func (*ansibleLang) Name() string { return languageName }

func (l *ansibleLang) start(c *config.Config) {
	l.tree = &tree{
		root:       c.RepoRoot,
		buildNames: c.ValidBuildFileNames,
		entries:    map[string]entries{},
		packages:   map[string]bool{"": true},
		builds:     map[string]*rule.File{},
		ignored:    bazelIgnored(c.RepoRoot),
		known:      map[string]*directory{},
	}
	l.server = &server{root: filepath.ToSlash(c.RepoRoot), ignored: l.tree.ignored}
	l.tree.server = l.server
}

func bazelIgnored(root string) []string {
	found := []string{}
	if file, err := os.Open(filepath.Join(root, ".bazelignore")); err == nil {
		defer file.Close()
		for lines := bufio.NewScanner(file); lines.Scan(); {
			if line := strings.TrimSpace(lines.Text()); line != "" && line[0] != '#' {
				found = append(found, clean(line))
			}
		}
	}
	return found
}

func set(names ...string) map[string]bool {
	found := map[string]bool{}
	for _, name := range names {
		found[name] = true
	}
	return found
}

func (*ansibleLang) Kinds() map[string]rule.KindInfo {
	content := func(extra ...string) rule.KindInfo {
		return rule.KindInfo{
			NonEmptyAttrs:  set("srcs"),
			MergeableAttrs: set("srcs"),
			ResolveAttrs:   set(append(extra, "edges", "anchors")...),
		}
	}
	return map[string]rule.KindInfo{
		roleKind:      content("deps", "roles_path"),
		playbookKind:  content("deps", "roles_path", "data"),
		tasksKind:     content("deps", "roles_path"),
		inventoryKind: content(),
		collectionKind: {
			NonEmptyAttrs:  set("srcs"),
			MergeableAttrs: set("srcs"),
			ResolveAttrs:   set("deps"),
		},
		configKind: {
			NonEmptyAttrs:  set("src"),
			MergeableAttrs: set("src"),
			ResolveAttrs:   set("deps", "plugins"),
		},
		lintKind: {
			NonEmptyAttrs:  set("target"),
			MergeableAttrs: set("config"),
		},
	}
}

func (l *ansibleLang) Loads() []rule.LoadInfo {
	return l.ApparentLoads(func(string) string { return "" })
}

func (*ansibleLang) ApparentLoads(apparentName func(string) string) []rule.LoadInfo {
	repo := apparentName("rules_ansible")
	if repo == "" {
		repo = "rules_ansible"
	}
	return []rule.LoadInfo{{
		Name: "@" + repo + "//ansible:defs.bzl",
		Symbols: []string{
			collectionKind, configKind, inventoryKind, lintKind, playbookKind, roleKind, tasksKind,
		},
	}}
}

// problem is something in the content that this extension can't settle.
type problem struct {
	level, where, message string
}

func (l *ansibleLang) report(s *settings, p problem) {
	if s.validate == "none" {
		return
	}
	if p.level == "error" && s.validate == "error" {
		l.failed = true
	} else {
		p.level = "warning"
	}
	l.problems[p.where+": "+p.message] = p
}

// AfterResolvingDeps runs once the BUILD files are written, in spite of its name.
func (l *ansibleLang) AfterResolvingDeps(context.Context) {
	l.finish()
	// An empty BUILD file would still keep its directory from the package above.
	// It is only empty by now if this run writes files, not if it prints a diff.
	for _, file := range l.emptied {
		if text, err := os.ReadFile(file); err == nil && strings.TrimSpace(string(text)) == "" {
			if err := os.Remove(file); err != nil {
				log.Print(err)
			}
		}
	}
}

// finish shows the problems. Gazelle has no hook between its last call of
// Resolve and the first BUILD file that it writes, so the last call comes here.
func (l *ansibleLang) finish() {
	if l.server != nil {
		l.server.stop()
	}
	l.gather()
	lines := sortedKeys(l.problems)
	sort.SliceStable(lines, func(i, j int) bool {
		return l.problems[lines[i]].level < l.problems[lines[j]].level
	})
	for _, line := range lines {
		fmt.Fprintf(os.Stderr, "%s: %s\n", l.problems[line].level, line)
	}
	l.problems = map[string]problem{}
	if l.failed {
		fmt.Fprintln(os.Stderr, "No BUILD file was changed. `# gazelle:"+validateDirective+" warn` lets a run go on.")
		os.Exit(1)
	}
}
