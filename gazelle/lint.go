package ansible

import (
	"github.com/bazelbuild/bazel-gazelle/label"
	"github.com/bazelbuild/bazel-gazelle/rule"
)

// lint writes a lint test for each rule of this package that has content of its
// own, if a directive names the configuration. The tests of removed rules go.
func (g *generator) lint() {
	tests := map[string][]*rule.Rule{}
	for _, r := range g.existing(lintKind) {
		if to, err := label.Parse(r.AttrString("target")); err == nil {
			if to = to.Abs("", g.args.Rel); to.Repo == "" && to.Pkg == g.args.Rel {
				tests[to.Name] = append(tests[to.Name], r)
			}
		}
	}
	for _, r := range g.gone {
		for _, test := range tests[g.linted(r)] {
			if !test.ShouldKeep() {
				g.remove(test)
			}
		}
	}
	if g.s.lintConfig == "" {
		return
	}
	for _, r := range g.result.Gen {
		target := g.linted(r)
		if target == "" {
			continue
		}
		name := ""
		if found := tests[target]; len(found) > 0 {
			name = found[0].Name()
		} else {
			name = g.name(r.Name()+"_lint_test", "")
		}
		test := rule.NewRule(lintKind, name)
		test.SetAttr("target", ":"+target)
		test.SetAttr("config", g.lintConfig())
		g.result.Gen = append(g.result.Gen, test)
		g.result.Imports = append(g.result.Imports, nil)
	}
}

// linted is the name of the target to lint for a rule, or nothing.
func (g *generator) linted(r *rule.Rule) string {
	switch kindOf(g.args.Config, r.Kind()) {
	case roleKind:
		return r.Name() + ".all"
	case playbookKind, tasksKind, inventoryKind:
		return r.Name()
	}
	return ""
}

func (g *generator) lintConfig() string {
	to, _ := label.Parse(g.s.lintConfig)
	return short(to, label.New("", g.args.Rel, ""))
}
