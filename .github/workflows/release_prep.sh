#!/usr/bin/env bash
# Writes rules_ansible-<tag>.tar.gz, with the version in its MODULE.bazel, and
# prints the release notes. It needs GNU tar and GITHUB_REPOSITORY.
set -o errexit -o nounset -o pipefail

tag=$1
prefix="rules_ansible-${tag#v}"
archive="rules_ansible-$tag.tar.gz"

scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT
git archive --format=tar --prefix="$prefix/" "$tag" | tar -x -C "$scratch"
for module in "$scratch/$prefix"/{,gazelle/}MODULE.bazel; do
  sed -i "s/version = \"0\.0\.0\"/version = \"${tag#v}\"/" "$module"
  grep -qF "    version = \"${tag#v}\"," "$module"
done

# Fixed order, owners and times, so that a tag always gives the same archive.
tar -c -C "$scratch" --sort=name --owner=0 --group=0 --numeric-owner \
  --mtime="@$(git log -1 --format=%ct "$tag")" "$prefix" | gzip --no-name > "$archive"
integrity="sha256-$(openssl dgst -sha256 -binary "$archive" | openssl base64 -A)"

cat <<EOF
Add this to \`MODULE.bazel\`:

\`\`\`starlark
bazel_dep(name = "rules_ansible")
archive_override(
    module_name = "rules_ansible",
    integrity = "$integrity",
    strip_prefix = "$prefix",
    urls = ["https://github.com/$GITHUB_REPOSITORY/releases/download/$tag/$archive"],
)
\`\`\`

For the Gazelle extension, add this too:

\`\`\`starlark
bazel_dep(name = "rules_ansible_gazelle_plugin")
archive_override(
    module_name = "rules_ansible_gazelle_plugin",
    integrity = "$integrity",
    strip_prefix = "$prefix/gazelle",
    urls = ["https://github.com/$GITHUB_REPOSITORY/releases/download/$tag/$archive"],
)
\`\`\`
EOF
