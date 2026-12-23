#!/usr/bin/env bash
# Writes rules_ansible-<tag>.tar.gz and prints the release notes.
set -o errexit -o nounset -o pipefail

tag=$1
prefix="rules_ansible-${tag#v}"
archive="rules_ansible-$tag.tar.gz"

git archive --format=tar --prefix="$prefix/" "$tag" | gzip --no-name > "$archive"
integrity="sha256-$(openssl dgst -sha256 -binary "$archive" | openssl base64 -A)"

cat <<EOF
Add this to \`MODULE.bazel\`:

\`\`\`starlark
bazel_dep(name = "rules_ansible")
archive_override(
    module_name = "rules_ansible",
    integrity = "$integrity",
    strip_prefix = "$prefix",
    urls = ["https://github.com/manneskjur/rules_ansible/releases/download/$tag/$archive"],
)
\`\`\`
EOF
