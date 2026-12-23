// Package lang proves that a Gazelle plugin can run the resolver from its runfiles.
package lang

import (
	"fmt"
	"log"
	"os"
	"os/exec"
	"path/filepath"

	"github.com/bazelbuild/bazel-gazelle/language"
	"github.com/bazelbuild/rules_go/go/runfiles"
)

var checker string

type lang struct{ language.BaseLang }

func NewLanguage() language.Language { return &lang{} }

func (*lang) Name() string { return "proto" }

func (*lang) GenerateRules(args language.GenerateArgs) language.GenerateResult {
	if args.Rel != "" {
		return language.GenerateResult{}
	}
	files, err := runfiles.New()
	if err != nil {
		log.Fatal(err)
	}
	path, err := files.Rlocation(checker)
	if err != nil {
		log.Fatal(err)
	}
	scratch, err := os.MkdirTemp("", "proto")
	if err != nil {
		log.Fatal(err)
	}
	main := filepath.Join(scratch, "main.yml")
	spec := filepath.Join(scratch, "spec.json")
	os.WriteFile(main, []byte("- include_tasks: '{{ x }}'\n"), 0o644)
	os.WriteFile(spec, []byte(fmt.Sprintf(`{"label": "//x", "role": "r", "files": ["r/tasks/main.yml"], "edges": {}, "paths": {"r/tasks/main.yml": %q}}`, main)), 0o644)
	command := exec.Command(path, spec, filepath.Join(scratch, "marker"))
	command.Env = append(os.Environ(), files.Env()...)
	output, err := command.CombinedOutput()
	fmt.Printf("PROTO %v\n%s\n", err, output)
	return language.GenerateResult{}
}
