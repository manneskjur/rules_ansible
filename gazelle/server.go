package ansible

import (
	"bufio"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"sort"
	"strings"

	"github.com/bazelbuild/rules_go/go/runfiles"
)

// launch is the runfiles path of a description of how to start the resolver.
// The build sets it.
var launch string

// server is the resolver, a Python program that runs from this binary's
// runfiles. It starts when the first Ansible content needs it.
type server struct {
	root    string
	ignored []string
	// Plugins are the names of the directories that ansible-core loads plugins from.
	Plugins []string

	command *exec.Cmd
	input   io.WriteCloser
	output  *bufio.Reader
}

// start runs the interpreter itself. The launchers that Bazel makes for Python
// programs need a shell or a runfiles tree, which Windows may not have.
func (s *server) start() error {
	files, err := runfiles.New()
	if err != nil {
		return fmt.Errorf("find runfiles: %w", err)
	}
	description, err := files.Rlocation(launch)
	if err != nil {
		return err
	}
	text, err := os.ReadFile(description)
	if err != nil {
		return err
	}
	var program struct {
		Python string
		Roots  map[string]string
	}
	if err := json.Unmarshal(text, &program); err != nil {
		return err
	}
	python, err := files.Rlocation(program.Python)
	if err != nil {
		return err
	}
	roots := []string{}
	for root, file := range program.Roots {
		if file == "" {
			found, err := files.Rlocation(root)
			if err != nil {
				return err
			}
			roots = append(roots, filepath.ToSlash(found))
			continue
		}
		found, err := files.Rlocation(root + "/" + file)
		if err != nil {
			return err
		}
		found = filepath.ToSlash(found)
		if !strings.HasSuffix(found, "/"+file) {
			return fmt.Errorf("the runfile %s/%s is at %s", root, file, found)
		}
		roots = append(roots, strings.TrimSuffix(found, "/"+file))
	}
	sort.Strings(roots)
	paths, err := json.Marshal(roots)
	if err != nil {
		return err
	}
	const code = "import json, sys; sys.path[:0] = json.loads(sys.argv.pop(1)); " +
		"from rules_ansible.resolver.generate import main; main()"
	s.command = exec.Command(python, "-I", "-B", "-c", code, string(paths))
	s.command.Stderr = os.Stderr
	if s.input, err = s.command.StdinPipe(); err != nil {
		return err
	}
	output, err := s.command.StdoutPipe()
	if err != nil {
		return err
	}
	s.output = bufio.NewReader(output)
	if err := s.command.Start(); err != nil {
		return err
	}
	return s.exchange(map[string]any{"root": s.root, "ignored": s.ignored}, s)
}

// call runs one command of the resolver.
func (s *server) call(command string, request map[string]any, answer any) error {
	if s.command == nil {
		if err := s.start(); err != nil {
			return fmt.Errorf("start the resolver: %w", err)
		}
	}
	request["command"] = command
	return s.exchange(request, answer)
}

func (s *server) exchange(request map[string]any, answer any) error {
	line, err := json.Marshal(request)
	if err != nil {
		return err
	}
	if _, err := s.input.Write(append(line, '\n')); err != nil {
		return err
	}
	line, err = s.output.ReadBytes('\n')
	if err != nil {
		return fmt.Errorf("the resolver stopped: %w", err)
	}
	var failed struct{ Failure string }
	if err := json.Unmarshal(line, &failed); err == nil && failed.Failure != "" {
		return fmt.Errorf("%s", failed.Failure)
	}
	return json.Unmarshal(line, answer)
}

func (s *server) stop() {
	if s.command != nil {
		s.input.Close()
		s.command.Wait()
		s.command = nil
	}
}
