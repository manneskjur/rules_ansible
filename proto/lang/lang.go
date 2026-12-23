// Package lang proves that a Gazelle plugin can run the resolver from its runfiles.
package lang

import (
	"encoding/json"
	"fmt"
	"log"
	"os"
	"os/exec"
	"path/filepath"
	"sort"
	"strings"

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
	text, err := os.ReadFile(path)
	if err != nil {
		log.Fatal(err)
	}
	var launch struct {
		Python string
		Roots  map[string]string
	}
	if err := json.Unmarshal(text, &launch); err != nil {
		log.Fatal(err)
	}
	python, err := files.Rlocation(launch.Python)
	if err != nil {
		log.Fatal(err)
	}
	roots := []string{}
	for root, file := range launch.Roots {
		found, err := files.Rlocation(root + "/" + file)
		if err != nil {
			log.Fatal(err)
		}
		found = filepath.ToSlash(found)
		if !strings.HasSuffix(found, "/"+file) {
			log.Fatalf("%s is not below %s", found, file)
		}
		roots = append(roots, strings.TrimSuffix(found, "/"+file))
	}
	sort.Strings(roots)
	paths, _ := json.Marshal(roots)
	code := "import json, sys; sys.path[:0] = json.loads(sys.argv.pop(1)); from rules_ansible.resolver.check import main; main()"
	command := exec.Command(python, "-I", "-B", "-c", code, string(paths), spec, filepath.Join(scratch, "marker"))
	output, err := command.CombinedOutput()
	fmt.Printf("PROTO %v\n%s\n", err, output)
	return language.GenerateResult{}
}
