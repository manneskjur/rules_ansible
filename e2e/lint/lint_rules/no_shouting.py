"""A rule of the project's own, which imports a library of the repository."""

from ansiblelint.file_utils import Lintable
from ansiblelint.rules import AnsibleLintRule
from ansiblelint.utils import Task
from lib.loud import is_loud


class NoShoutingRule(AnsibleLintRule):
    id = "no-shouting"
    description = "Task names are not all capitals."
    severity = "LOW"
    tags = ["opt-in"]  # noqa: RUF012
    version_changed = "1.0.0"

    def matchtask(self, task: Task, file: Lintable | None = None) -> bool:
        return is_loud(task.get("name") or "")
