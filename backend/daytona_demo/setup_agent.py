"""Bounded setup-agent remediation for repo demo sandboxes."""

from __future__ import annotations

import json
import shlex
from dataclasses import dataclass, field
from typing import Any, Callable


@dataclass(slots=True)
class SetupAgentAction:
    action_type: str
    command: str
    cwd: str | None
    reason: str
    success: bool
    output: str = ""


@dataclass(slots=True)
class SetupAgentResult:
    resolved: bool
    reason: str | None = None
    actions: list[SetupAgentAction] = field(default_factory=list)

    def to_metadata(self) -> dict[str, Any]:
        return {
            "resolved": self.resolved,
            "reason": self.reason,
            "actions": [
                {
                    "action_type": action.action_type,
                    "command": action.command,
                    "cwd": action.cwd,
                    "reason": action.reason,
                    "success": action.success,
                    "output": action.output[-2000:],
                }
                for action in self.actions
            ],
        }


CommandRunner = Callable[[str, str | None, dict[str, str] | None, int | None], Any]


class RepoDemoSetupAgent:
    """Small deterministic agent for safe setup remediation inside a sandbox."""

    def __init__(self, *, command_runner: CommandRunner) -> None:
        self._command_runner = command_runner

    def remediate_setup_failure(
        self,
        *,
        failed_step: dict[str, Any],
        error: Exception,
        cwd: str | None,
        env_vars: dict[str, str],
    ) -> SetupAgentResult:
        error_text = str(error)
        step_context = "\n".join(
            str(part)
            for part in (
                failed_step.get("name"),
                failed_step.get("command"),
                failed_step.get("cwd"),
            )
            if part
        )
        if self._is_prisma_migrate_failure(step_context, error_text):
            return self._remediate_prisma_migrate(
                cwd=cwd,
                env_vars=env_vars,
                error_text=error_text,
            )
        return SetupAgentResult(
            resolved=False,
            reason="No safe remediation is registered for this setup failure.",
        )

    @staticmethod
    def _is_prisma_migrate_failure(step_name: str, error_text: str) -> bool:
        lowered = f"{step_name}\n{error_text}".lower()
        if "prisma" not in lowered:
            return False
        return (
            "database migrate" in lowered
            or "migrate deploy" in lowered
            or "binaries.prisma.sh" in lowered
            or "schema-engine" in lowered
            or "schema_engine" in lowered
            or "query_engine" in lowered
            or "libquery_engine" in lowered
        )

    def _remediate_prisma_migrate(
        self,
        *,
        cwd: str | None,
        env_vars: dict[str, str],
        error_text: str,
    ) -> SetupAgentResult:
        actions: list[SetupAgentAction] = []
        inspect_command = (
            "node -e "
            + shlex.quote(
                """
const fs = require('fs');
const pkg = fs.existsSync('package.json') ? JSON.parse(fs.readFileSync('package.json', 'utf8')) : {};
const hasMigrations = fs.existsSync('prisma/migrations') && fs.readdirSync('prisma/migrations').some((name) => !name.startsWith('.'));
const hasSchema = fs.existsSync('prisma/schema.prisma');
console.log(JSON.stringify({ hasSchema, hasMigrations, scripts: pkg.scripts || {} }));
""".strip()
            )
        )
        inspect = self._run_action(
            actions,
            action_type="inspect",
            command=inspect_command,
            cwd=cwd,
            env_vars=env_vars,
            timeout=30,
            reason="Inspect Prisma schema, migrations, and package scripts before choosing a demo-safe fallback.",
        )
        if not inspect.success:
            return SetupAgentResult(
                resolved=False,
                reason="Could not inspect Prisma project after migrate failure.",
                actions=actions,
            )

        try:
            project = json.loads((inspect.output or "{}").strip().splitlines()[-1])
        except Exception:
            project = {}

        if not project.get("hasSchema"):
            return SetupAgentResult(
                resolved=False,
                reason="Prisma migration failed, but no prisma/schema.prisma was found for a safe fallback.",
                actions=actions,
            )

        if not project.get("hasMigrations"):
            db_push = self._run_action(
                actions,
                action_type="demo_safe_command_substitution",
                command=self._retry_command("npx prisma db push --skip-generate"),
                cwd=cwd,
                env_vars=env_vars,
                timeout=1800,
                reason=(
                    "No Prisma migration files were found. For an isolated demo database, "
                    "`prisma db push --skip-generate` safely syncs the schema without relying on migration history."
                ),
            )
            if db_push.success:
                return SetupAgentResult(
                    resolved=True,
                    reason="Replaced Prisma migrate with demo-safe db push because no migration files exist.",
                    actions=actions,
                )

        generate = self._run_action(
            actions,
            action_type="retry",
            command=self._retry_command("npx prisma generate"),
            cwd=cwd,
            env_vars=env_vars,
            timeout=1800,
            reason="Retry Prisma engine download/generate separately to recover from transient binary fetch failures.",
        )
        if generate.success:
            return SetupAgentResult(
                resolved=True,
                reason="Prisma generate succeeded after migrate failure; continuing setup.",
                actions=actions,
            )

        return SetupAgentResult(
            resolved=False,
            reason=f"Prisma remediation failed after safe fallbacks. Original error: {error_text[-1000:]}",
            actions=actions,
        )

    def _run_action(
        self,
        actions: list[SetupAgentAction],
        *,
        action_type: str,
        command: str,
        cwd: str | None,
        env_vars: dict[str, str],
        timeout: int,
        reason: str,
    ) -> SetupAgentAction:
        try:
            response = self._command_runner(command, cwd, env_vars or None, timeout)
            output = str(getattr(response, "result", "") or "")
            success = int(getattr(response, "exit_code", 1) or 0) == 0
        except Exception as exc:
            output = str(exc)
            success = False
        action = SetupAgentAction(
            action_type=action_type,
            command=command,
            cwd=cwd,
            reason=reason,
            success=success,
            output=output,
        )
        actions.append(action)
        return action

    @staticmethod
    def _retry_command(command: str, *, attempts: int = 3, sleep_seconds: int = 8) -> str:
        script = (
            f"for i in $(seq 1 {attempts}); do "
            f"{command} && exit 0; "
            f"sleep {sleep_seconds}; "
            "done; exit 1"
        )
        return f"bash -lc {shlex.quote(script)}"
