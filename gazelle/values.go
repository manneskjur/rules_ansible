package ansible

import (
	"sort"

	"github.com/bazelbuild/bazel-gazelle/rule"
	bzl "github.com/bazelbuild/buildtools/build"
)

// initial is a value for a new rule. Whatever a rule already has stays.
type initial struct{ value any }

func (i initial) BzlExpr() bzl.Expr { return rule.ExprFromValue(i.value) }

func (i initial) Merge(other bzl.Expr) bzl.Expr {
	if other == nil {
		return i.BzlExpr()
	}
	return other
}

// listValue is a list of labels.
type listValue struct {
	items []string
	// only adds to what is there, because something may be missing from items.
	incomplete bool
}

func (l listValue) BzlExpr() bzl.Expr { return stringList(l.items) }

func (l listValue) Merge(other bzl.Expr) bzl.Expr {
	if other == nil {
		return l.BzlExpr()
	}
	if _, ok := other.(*bzl.ListExpr); !ok {
		if l.incomplete || rule.ShouldKeep(other) {
			return other
		}
		return emptyAsNil(stringList(l.items))
	}
	return emptyAsNil(mergeList(l.items, other.(*bzl.ListExpr), l.incomplete))
}

// mapValue is a dictionary of strings.
type mapValue map[string]string

func (m mapValue) BzlExpr() bzl.Expr { return rule.ExprFromValue(map[string]string(m)) }

// Merge adds to the dictionary. An entry that is there wins.
func (m mapValue) Merge(other bzl.Expr) bzl.Expr {
	dict, ok := other.(*bzl.DictExpr)
	if !ok {
		if other != nil {
			return other
		}
		return m.BzlExpr()
	}
	have := map[string]bool{}
	for _, entry := range dict.List {
		if key, ok := entry.Key.(*bzl.StringExpr); ok {
			have[key.Value] = true
		}
	}
	merged := *dict
	merged.List = append([]*bzl.KeyValueExpr{}, dict.List...)
	for _, key := range sortedKeys(m) {
		if !have[key] {
			merged.List = append(merged.List, &bzl.KeyValueExpr{
				Key:   &bzl.StringExpr{Value: key},
				Value: &bzl.StringExpr{Value: m[key]},
			})
		}
	}
	return &merged
}

// edgesValue is what each file reads.
type edgesValue map[string][]string

func (e edgesValue) BzlExpr() bzl.Expr {
	dict := &bzl.DictExpr{ForceMultiLine: true}
	for _, file := range sortedKeys(e) {
		dict.List = append(dict.List, &bzl.KeyValueExpr{
			Key:   &bzl.StringExpr{Value: file},
			Value: stringList(e[file]),
		})
	}
	return dict
}

// Merge replaces the dictionary, apart from the entries and labels marked `# keep`.
func (e edgesValue) Merge(other bzl.Expr) bzl.Expr {
	dict, ok := other.(*bzl.DictExpr)
	if !ok {
		return emptyAsNil(e.BzlExpr())
	}
	merged := *dict
	merged.List = nil
	merged.ForceMultiLine = true
	seen := map[string]bool{}
	for _, entry := range dict.List {
		key, ok := entry.Key.(*bzl.StringExpr)
		if !ok || rule.ShouldKeep(entry) || rule.ShouldKeep(entry.Key) {
			if ok {
				seen[key.Value] = true
			}
			merged.List = append(merged.List, entry)
			continue
		}
		if seen[key.Value] {
			continue
		}
		seen[key.Value] = true
		var value bzl.Expr
		if list, ok := entry.Value.(*bzl.ListExpr); ok {
			value = emptyAsNil(mergeList(e[key.Value], list, false))
		} else if rule.ShouldKeep(entry.Value) {
			value = entry.Value
		} else {
			value = emptyAsNil(stringList(e[key.Value]))
		}
		if value != nil {
			changed := *entry
			changed.Value = value
			merged.List = append(merged.List, &changed)
		}
	}
	for _, file := range sortedKeys(e) {
		if !seen[file] {
			merged.List = append(merged.List, &bzl.KeyValueExpr{
				Key:   &bzl.StringExpr{Value: file},
				Value: stringList(e[file]),
			})
		}
	}
	sort.SliceStable(merged.List, func(i, j int) bool {
		return keyOf(merged.List[i]) < keyOf(merged.List[j])
	})
	return emptyAsNil(&merged)
}

func keyOf(entry *bzl.KeyValueExpr) string {
	if key, ok := entry.Key.(*bzl.StringExpr); ok {
		return key.Value
	}
	return ""
}

// mergeList keeps the comments of what stays, and the entries marked `# keep`.
func mergeList(items []string, old *bzl.ListExpr, keepAll bool) *bzl.ListExpr {
	wanted := map[string]bool{}
	for _, item := range items {
		wanted[item] = true
	}
	merged := *old
	merged.List = nil
	have := map[string]bool{}
	for _, one := range old.List {
		text, isString := one.(*bzl.StringExpr)
		if keepAll || rule.ShouldKeep(one) || isString && wanted[text.Value] {
			if isString {
				if have[text.Value] {
					continue
				}
				have[text.Value] = true
			}
			merged.List = append(merged.List, one)
		}
	}
	for _, item := range items {
		if !have[item] {
			have[item] = true
			merged.List = append(merged.List, &bzl.StringExpr{Value: item})
		}
	}
	sortStrings(merged.List)
	return &merged
}

func sortStrings(list []bzl.Expr) {
	sort.SliceStable(list, func(i, j int) bool {
		a, isString := list[i].(*bzl.StringExpr)
		b, isOther := list[j].(*bzl.StringExpr)
		return isString && isOther && labelLess(a.Value, b.Value)
	})
}

// labelLess is the order in which buildifier sorts labels: files, then this
// package's targets, this repository's, and those of others.
func labelLess(a, b string) bool {
	rank := func(label string) int {
		switch {
		case label == "":
			return 0
		case label[0] == ':':
			return 2
		case label[0] == '/':
			return 3
		case label[0] == '@':
			return 4
		}
		return 1
	}
	if x, y := rank(a), rank(b); x != y {
		return x < y
	}
	return a < b
}

func stringList(items []string) *bzl.ListExpr {
	list := &bzl.ListExpr{}
	for _, item := range items {
		list.List = append(list.List, &bzl.StringExpr{Value: item})
	}
	sortStrings(list.List)
	return list
}

func emptyAsNil(value bzl.Expr) bzl.Expr {
	switch value := value.(type) {
	case *bzl.ListExpr:
		if len(value.List) == 0 {
			return nil
		}
	case *bzl.DictExpr:
		if len(value.List) == 0 {
			return nil
		}
	}
	return value
}

// dictKeys are the keys of a literal dictionary, or the members of a literal list.
func dictKeys(value bzl.Expr) []string {
	keys := []string{}
	switch value := value.(type) {
	case *bzl.DictExpr:
		for _, entry := range value.List {
			if key, ok := entry.Key.(*bzl.StringExpr); ok {
				keys = append(keys, key.Value)
			}
		}
	case *bzl.ListExpr:
		for _, member := range value.List {
			if text, ok := member.(*bzl.StringExpr); ok {
				keys = append(keys, text.Value)
			}
		}
	}
	return keys
}

func dictStrings(value bzl.Expr) map[string]string {
	found := map[string]string{}
	if dict, ok := value.(*bzl.DictExpr); ok {
		for _, entry := range dict.List {
			key, isKey := entry.Key.(*bzl.StringExpr)
			text, isText := entry.Value.(*bzl.StringExpr)
			if isKey && isText {
				found[key.Value] = text.Value
			}
		}
	}
	return found
}

func sortedKeys[V any](m map[string]V) []string {
	keys := make([]string, 0, len(m))
	for key := range m {
		keys = append(keys, key)
	}
	sort.Strings(keys)
	return keys
}
