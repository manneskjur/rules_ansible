package ansible

import (
	"log"
	"path"
	"path/filepath"
	"regexp"
	"strings"

	"github.com/bazelbuild/bazel-gazelle/config"
	"github.com/bazelbuild/bazel-gazelle/label"
	"github.com/bazelbuild/bazel-gazelle/rule"
)

const (
	extensionDirective   = "ansible_extension"
	anchorDirective      = "ansible_anchor"
	rolesPathDirective   = "ansible_roles_path"
	collectionsDirective = "ansible_collections_repo"
	visibilityDirective  = "ansible_visibility"
	validateDirective    = "ansible_validate_references"
	lintConfigDirective  = "ansible_lint_config"
)

// settings are those of one directory. Its subdirectories start with a copy.
type settings struct {
	enabled bool
	anchors map[string]string
	// rolesPath has the directories of `roles_path`, from a directive or an ansible.cfg.
	rolesPath       []string
	collectionsRepo string
	visibility      []string
	// defaultVisibility is Gazelle's own setting, which doesn't reach new BUILD files.
	defaultVisibility []string
	validate          string
	// lintConfig is the ansible_lint_config of the lint tests, if they are wanted.
	lintConfig string

	// project is the nearest directory with playbooks or an ansible.cfg, or none.
	project    string
	hasProject bool
	// role is the directory of the role that this one is in, or none.
	role string
	// collection is the collection of this repository that the directory is in.
	collection    string
	collectionDir string
}

func settingsOf(c *config.Config) *settings {
	if found, ok := c.Exts[languageName].(*settings); ok {
		return found
	}
	return &settings{enabled: true, validate: "error", collectionsRepo: "ansible_collections"}
}

func (*ansibleLang) KnownDirectives() []string {
	return []string{
		extensionDirective, anchorDirective, rolesPathDirective,
		collectionsDirective, visibilityDirective, validateDirective,
		lintConfigDirective,
	}
}

func (l *ansibleLang) Configure(c *config.Config, rel string, f *rule.File) {
	if l.tree == nil {
		l.start(c)
	}
	own := *settingsOf(c)
	s := &own
	c.Exts[languageName] = s
	if f != nil {
		s.apply(rel, f)
		l.tree.packages[rel] = true
		l.tree.builds[rel] = f
		l.notePython(c, rel, f.Rules)
	}
	if !s.enabled || s.role != "" {
		return
	}
	here := l.tree.describe(rel)
	if galaxy := here.Galaxy; galaxy != nil && galaxy.Error != "" {
		l.report(s, problem{"undeclared", join(rel, "galaxy.yml"), galaxy.Error})
	} else if galaxy != nil {
		s.collection = galaxy.Namespace + "." + galaxy.Name
		s.collectionDir = rel
	}
	if here.Config != nil {
		if here.Config.Error != "" {
			l.report(s, problem{"error", join(rel, "ansible.cfg"), here.Config.Error})
		}
		if here.Config.RolesPath != nil && !hasDirective(f, rolesPathDirective) {
			s.rolesPath = here.Config.RolesPath
		}
	}
	if s.isForRoles(rel) && here.Role {
		s.role = rel
		return
	}
	if here.Config != nil || len(here.Playbooks) > 0 {
		s.project, s.hasProject = rel, true
	}
}

// isForRoles says whether a directory is below one that holds roles.
func (s *settings) isForRoles(rel string) bool {
	for dir := rel; dir != ""; {
		dir = parent(dir)
		if path.Base(dir) == "roles" || contains(s.rolesPath, dir) {
			return true
		}
	}
	return false
}

var repoName = regexp.MustCompile(`^[A-Za-z0-9_.+~-]+$`)

// inside is a directory of a directive, which has to be in the repository.
func inside(value string, wrong func(string)) string {
	dir := clean(strings.Trim(value, "/"))
	if dir == ".." || strings.HasPrefix(dir, "../") {
		wrong("a directory in the repository, relative to its root")
	}
	return dir
}

func hasDirective(f *rule.File, key string) bool {
	if f != nil {
		for _, directive := range f.Directives {
			if directive.Key == key {
				return true
			}
		}
	}
	return false
}

func (s *settings) apply(rel string, f *rule.File) {
	copied, cleared := false, false
	for _, directive := range f.Directives {
		value := strings.TrimSpace(directive.Value)
		wrong := func(want string) {
			log.Fatalf("%s: `# gazelle:%s %s`: expected %s", join(rel, filepath.Base(f.Path)), directive.Key, value, want)
		}
		switch directive.Key {
		case extensionDirective:
			switch value {
			case "enabled", "disabled":
				s.enabled = value == "enabled"
			default:
				wrong("`enabled` or `disabled`")
			}
		case anchorDirective:
			fields := strings.Fields(value)
			if len(fields) == 0 || len(fields) > 2 {
				wrong("a variable and the directory it holds, relative to the repository's root")
			}
			if !copied {
				anchors := map[string]string{}
				for name, dir := range s.anchors {
					anchors[name] = dir
				}
				s.anchors, copied = anchors, true
			}
			dir := ""
			if len(fields) == 2 {
				dir = inside(fields[1], wrong)
			}
			s.anchors[fields[0]] = dir
		case rolesPathDirective:
			if !cleared {
				s.rolesPath, cleared = nil, true
			}
			for _, dir := range strings.Fields(value) {
				s.rolesPath = append(s.rolesPath[:len(s.rolesPath):len(s.rolesPath)], inside(dir, wrong))
			}
		case collectionsDirective:
			s.collectionsRepo = strings.TrimPrefix(value, "@")
			if !repoName.MatchString(s.collectionsRepo) {
				wrong("the name of a repository")
			}
		case visibilityDirective:
			s.visibility = strings.FieldsFunc(value, func(r rune) bool { return r == ',' || r == ' ' })
			for _, one := range s.visibility {
				if to, err := label.Parse(one); err != nil || to.Relative {
					wrong("labels such as `//visibility:public` or `//a:__subpackages__`")
				}
			}
		case "default_visibility":
			s.defaultVisibility = strings.Split(value, ",")
		case validateDirective:
			switch value {
			case "error", "warn", "none":
				s.validate = value
			default:
				wrong("`error`, `warn` or `none`")
			}
		case lintConfigDirective:
			s.lintConfig = ""
			if value != "" {
				to, err := label.Parse(value)
				if err != nil {
					wrong("the label of an `ansible_lint_config`, or nothing")
				}
				s.lintConfig = to.Abs("", rel).String()
			}
		}
	}
}
