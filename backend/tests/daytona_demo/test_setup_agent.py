from __future__ import annotations

from types import SimpleNamespace

from daytona_demo.setup_agent import RepoDemoSetupAgent


def test_setup_agent_replaces_prisma_migrate_with_db_push_when_no_migrations() -> None:
    calls: list[dict] = []

    def runner(command, cwd, env, timeout):
        calls.append({"command": command, "cwd": cwd, "env": env, "timeout": timeout})
        if "node -e" in command:
            return SimpleNamespace(
                exit_code=0,
                result='{"hasSchema":true,"hasMigrations":false,"scripts":{}}\n',
            )
        if "prisma db push --skip-generate" in command:
            return SimpleNamespace(exit_code=0, result="schema pushed")
        return SimpleNamespace(exit_code=1, result="unexpected")

    agent = RepoDemoSetupAgent(command_runner=runner)
    result = agent.remediate_setup_failure(
        failed_step={
            "name": "database migrate",
            "command": "npx prisma migrate deploy",
        },
        error=RuntimeError("schema-engine.gz.sha256 failed, reason: read ECONNRESET"),
        cwd="/workspace/app",
        env_vars={"DATABASE_URL": "postgresql://example"},
    )

    assert result.resolved is True
    assert result.reason
    assert "db push" in result.reason
    assert any("prisma db push --skip-generate" in call["command"] for call in calls)
    assert result.actions[1].action_type == "demo_safe_command_substitution"


def test_setup_agent_declines_unknown_failures() -> None:
    agent = RepoDemoSetupAgent(
        command_runner=lambda command, cwd, env, timeout: SimpleNamespace(exit_code=0, result="")
    )

    result = agent.remediate_setup_failure(
        failed_step={"name": "install dependencies", "command": "npm install"},
        error=RuntimeError("package not found"),
        cwd="/workspace/app",
        env_vars={},
    )

    assert result.resolved is False
    assert "No safe remediation" in str(result.reason)
