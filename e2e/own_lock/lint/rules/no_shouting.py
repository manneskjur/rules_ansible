"""A rule of the project's own."""

from ansiblelint.file_utils import Lintable
from ansiblelint.rules import AnsibleLintRule
from ansiblelint.utils import Task


class NoShoutingRule(AnsibleLintRule):
    id = "no-shouting"
    description = "Task names are not all capitals."
    severity = "LOW"
    tags = ["opt-in"]  # noqa: RUF012
    version_changed = "1.0.0"

    def matchtask(self, task: Task, file: Lintable | None = None) -> bool:
        return (task.get("name") or "").isupper()
