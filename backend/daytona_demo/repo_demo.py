"""Repo-to-running-demo planning helpers for Daytona sandboxes."""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path
from typing import Any

from .service import DaytonaSandboxError

HOBBES_CONFIG_FILENAME = "hobbes.config.ts"
DEFAULT_DATABASE_URL = "postgresql://hobbes_demo:hobbes_demo@127.0.0.1:5432/hobbes_demo"
DEFAULT_DEMO_EMAIL = "demo@hobbes.local"
DEFAULT_DEMO_PASSWORD = "password"

_PACKAGE_LOCKS = (
    ("pnpm-lock.yaml", "pnpm"),
    ("package-lock.json", "npm"),
    ("npm-shrinkwrap.json", "npm"),
    ("yarn.lock", "yarn"),
)
_SKIP_DIRS = {".git", "node_modules", ".next", "dist", "build", "coverage"}
_FRONTEND_API_ENV_VARS = (
    "VITE_API_URL",
    "NEXT_PUBLIC_API_URL",
    "REACT_APP_API_URL",
    "PUBLIC_API_URL",
)


class HobbesConfigError(ValueError):
    """Raised when a Hobbes demo config cannot be parsed or planned."""


def parse_hobbes_config_ts(content: str) -> dict[str, Any]:
    """Parse the constrained `export default { ... }` config shape used by MVPs."""

    object_source = _extract_default_object(content)
    json_source = _typescript_object_to_json(object_source)
    try:
        parsed = json.loads(json_source)
    except json.JSONDecodeError as exc:
        raise HobbesConfigError(
            "hobbes.config.ts must export a plain object with JSON-compatible values."
        ) from exc
    if not isinstance(parsed, dict):
        raise HobbesConfigError("hobbes.config.ts default export must be an object.")
    return parsed


def load_or_infer_hobbes_config(repo_path: str | Path) -> dict[str, Any]:
    """Load `hobbes.config.ts` from a local repo, or infer a conservative MVP config."""

    root = Path(repo_path).expanduser().resolve()
    if not root.exists() or not root.is_dir():
        raise HobbesConfigError(f"Local repo path does not exist: {root}")

    config_path = root / HOBBES_CONFIG_FILENAME
    if config_path.exists():
        config = parse_hobbes_config_ts(config_path.read_text(encoding="utf-8"))
        return {
            "source": "hobbes.config.ts",
            "config": _normalize_config(config),
            "detected": _detect_repo(root),
            "warnings": [],
        }

    detected = _detect_repo(root)
    config, warnings = _infer_config_from_detection(detected)
    warnings.insert(
        0,
        "No hobbes.config.ts found; inferred a best-effort MVP config from package metadata.",
    )

    return {
        "source": "inferred",
        "config": config,
        "detected": detected,
        "warnings": warnings,
    }


def load_or_infer_hobbes_config_from_files(
    files: dict[str, str],
    *,
    root_dir: str | None = None,
) -> dict[str, Any]:
    """Load or infer a config from selected files fetched from a remote repo."""

    scoped_files = _scope_file_map(files, root_dir=root_dir)
    config_content = scoped_files.get(HOBBES_CONFIG_FILENAME)
    if config_content:
        config = parse_hobbes_config_ts(config_content)
        return {
            "source": "hobbes.config.ts",
            "config": _normalize_config(config),
            "detected": _detect_repo_from_files(scoped_files),
            "warnings": [],
        }

    detected = _detect_repo_from_files(scoped_files)
    config, warnings = _infer_config_from_detection(detected)
    warnings.insert(
        0,
        "No hobbes.config.ts found; inferred a best-effort MVP config from package metadata.",
    )
    return {
        "source": "inferred",
        "config": config,
        "detected": detected,
        "warnings": warnings,
    }


def build_daytona_launch_plan(
    *,
    organization_id: str,
    repo_url: str,
    config: dict[str, Any],
    branch: str | None = None,
    package_manager: str = "npm",
    name: str | None = None,
    base_image: str = "mcr.microsoft.com/playwright:v1.51.1-noble",
    preview_expires_in_seconds: int = 3600,
    public: bool = True,
    create_timeout_seconds: int = 300,
) -> dict[str, Any]:
    """Convert a Hobbes config into the existing Daytona launch contract."""

    normalized = _normalize_config(config)
    services = normalized.get("services") or {}
    if not services:
        raise DaytonaSandboxError("hobbes.config.ts must define at least one service.")

    package_manager = _normalize_package_manager(package_manager)
    env_vars = {
        "HOBBES_SANDBOX": "true",
        "NODE_ENV": "development",
        **{str(k): str(v) for k, v in (normalized.get("env") or {}).items()},
    }

    database = normalized.get("database")
    setup_steps = [_install_step(package_manager)]
    _apply_same_origin_api_routing(
        env_vars=env_vars,
        setup_steps=setup_steps,
        services=services,
    )
    if database:
        db_env_var = str(database.get("envVar") or "DATABASE_URL")
        db_url = str(database.get("url") or DEFAULT_DATABASE_URL)
        env_vars[db_env_var] = db_url
        if database.get("type") == "postgres":
            setup_steps.append(_postgres_setup_step())
        migrate = database.get("migrate")
        if migrate:
            setup_steps.append(
                {
                    "name": "database migrate",
                    "command": str(migrate),
                    "cwd": _database_command_cwd(normalized),
                    "timeout_seconds": 1800,
                    "agent_remediation": True,
                }
            )
        seed = database.get("seed")
        if seed:
            setup_steps.append(
                {
                    "name": "database seed",
                    "command": str(seed),
                    "cwd": _database_command_cwd(normalized),
                    "timeout_seconds": 1800,
                }
            )

    daytona_services = []
    for service_name, service in services.items():
        service_cwd = _join_repo_path(service.get("cwd"))
        is_frontend = service_name == "frontend"
        daytona_services.append(
            {
                "name": str(service_name),
                "command": str(service["command"]),
                "cwd": service_cwd,
                "port": int(service["port"]),
                "env_vars": {},
                "readiness_timeout_seconds": int(service.get("readinessTimeoutSeconds") or 180),
                "preview": bool(service.get("preview", is_frontend)),
                "primary": bool(service.get("primary", is_frontend)),
            }
        )

    if not any(service["primary"] for service in daytona_services):
        daytona_services[0]["primary"] = True

    return {
        "organization_id": organization_id,
        "repositories": [
            {
                "name": "app",
                "repo_url": repo_url,
                "branch": branch,
                "path": "app",
                "shallow_clone": True,
            }
        ],
        "env_files": [],
        "setup_steps": setup_steps,
        "services": daytona_services,
        "env_vars": env_vars,
        "name": name,
        "base_image": base_image,
        "language": "javascript",
        "preview_expires_in_seconds": preview_expires_in_seconds,
        "public": public,
        "create_timeout_seconds": create_timeout_seconds,
        "hobbes_config": normalized,
        "demo": normalized.get("demo") or {},
    }


def _extract_default_object(content: str) -> str:
    stripped = _strip_comments(content)
    match = re.search(r"export\s+default\s+", stripped)
    if not match:
        raise HobbesConfigError("hobbes.config.ts must contain `export default { ... }`.")
    start = stripped.find("{", match.end())
    if start == -1:
        raise HobbesConfigError("hobbes.config.ts default export must be an object.")

    depth = 0
    quote: str | None = None
    escaped = False
    for index in range(start, len(stripped)):
        char = stripped[index]
        if quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
            continue
        if char in {'"', "'"}:
            quote = char
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return stripped[start : index + 1]
    raise HobbesConfigError("hobbes.config.ts default export object is not closed.")


def _strip_comments(content: str) -> str:
    result: list[str] = []
    index = 0
    quote: str | None = None
    escaped = False
    while index < len(content):
        char = content[index]
        next_char = content[index + 1] if index + 1 < len(content) else ""
        if quote:
            result.append(char)
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
            index += 1
            continue
        if char in {'"', "'"}:
            quote = char
            result.append(char)
            index += 1
            continue
        if char == "/" and next_char == "/":
            index += 2
            while index < len(content) and content[index] not in "\r\n":
                index += 1
            continue
        if char == "/" and next_char == "*":
            index += 2
            while index + 1 < len(content) and content[index : index + 2] != "*/":
                index += 1
            index += 2
            continue
        result.append(char)
        index += 1
    return "".join(result)


_DOUBLE_QUOTED_STRING_PATTERN = r'"(?:\\.|[^"\\])*"'
_UNQUOTED_KEY_PATTERN = r"([{\[,]\s*)([A-Za-z_$][\w$]*)\s*:"
_QUOTE_OR_KEY_PATTERN = re.compile(
    rf"{_DOUBLE_QUOTED_STRING_PATTERN}|{_UNQUOTED_KEY_PATTERN}"
)
_TRAILING_COMMA_OUTSIDE_STRING_PATTERN = re.compile(
    rf'{_DOUBLE_QUOTED_STRING_PATTERN}|(,\s*)([}}\]])'
)


def _typescript_object_to_json(source: str) -> str:
    source = _convert_single_quoted_strings(source)

    def _quote_key(match: re.Match[str]) -> str:
        # Group 1 (prefix) only matches when this is an unquoted key, not a string literal.
        if match.group(1) is None:
            return match.group(0)
        return f'{match.group(1)}"{match.group(2)}":'

    source = _QUOTE_OR_KEY_PATTERN.sub(_quote_key, source)

    def _strip_trailing_comma(match: re.Match[str]) -> str:
        if match.group(1) is None:
            return match.group(0)
        return match.group(2)

    source = _TRAILING_COMMA_OUTSIDE_STRING_PATTERN.sub(_strip_trailing_comma, source)
    return source


_SINGLE_QUOTE_ESCAPES = {
    "n": "\n",
    "t": "\t",
    "r": "\r",
    "b": "\b",
    "f": "\f",
    "v": "\v",
    "0": "\0",
    "'": "'",
    '"': '"',
    "\\": "\\",
    "/": "/",
}


def _convert_single_quoted_strings(source: str) -> str:
    """Convert TypeScript single-quoted strings into JSON double-quoted strings.

    Tracks whether the cursor is inside a double-quoted string so that
    apostrophes inside double-quoted values (e.g. "it's working") are not
    misread as string delimiters. Standard JS escape sequences (\\n, \\t, etc.)
    are decoded to their actual characters before being re-encoded by
    json.dumps.
    """

    result: list[str] = []
    index = 0
    in_double_quote = False
    double_quote_escaped = False
    while index < len(source):
        char = source[index]

        if in_double_quote:
            result.append(char)
            if double_quote_escaped:
                double_quote_escaped = False
            elif char == "\\":
                double_quote_escaped = True
            elif char == '"':
                in_double_quote = False
            index += 1
            continue

        if char == '"':
            result.append(char)
            in_double_quote = True
            index += 1
            continue

        if char != "'":
            result.append(char)
            index += 1
            continue

        index += 1
        value: list[str] = []
        escaped = False
        while index < len(source):
            current = source[index]
            if escaped:
                value.append(_SINGLE_QUOTE_ESCAPES.get(current, current))
                escaped = False
            elif current == "\\":
                escaped = True
            elif current == "'":
                break
            else:
                value.append(current)
            index += 1
        else:
            raise HobbesConfigError("Unterminated string in hobbes.config.ts.")
        result.append(json.dumps("".join(value)))
        index += 1
    return "".join(result)


def _normalize_config(config: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(config)
    normalized["services"] = {
        str(name): _normalize_service_config(service)
        for name, service in (normalized.get("services") or {}).items()
    }
    database = normalized.get("database")
    if database:
        normalized["database"] = _normalize_database_config(database)
    normalized["env"] = {str(k): str(v) for k, v in (normalized.get("env") or {}).items()}
    if "demo" in normalized and normalized["demo"] is not None:
        normalized["demo"] = dict(normalized["demo"])
    return normalized


def _normalize_service_config(service: Any) -> dict[str, Any]:
    if not isinstance(service, dict):
        raise HobbesConfigError("Each service config must be an object.")
    if not service.get("command"):
        raise HobbesConfigError("Each service must define command.")
    if not service.get("port"):
        raise HobbesConfigError("Each service must define port.")
    normalized = dict(service)
    normalized["cwd"] = _normalize_relative_path(normalized.get("cwd")) or "."
    normalized["port"] = int(normalized["port"])
    return normalized


def _normalize_database_config(database: Any) -> dict[str, Any]:
    if not isinstance(database, dict):
        raise HobbesConfigError("database config must be an object.")
    normalized = dict(database)
    normalized["type"] = str(normalized.get("type") or "postgres")
    normalized["envVar"] = str(normalized.get("envVar") or normalized.get("env_var") or "DATABASE_URL")
    return normalized


def _normalize_relative_path(value: Any) -> str | None:
    if value is None:
        return None
    stripped = str(value).strip().strip("/")
    if not stripped or stripped == ".":
        return None
    parts = [part for part in stripped.split("/") if part]
    if any(part in {".", ".."} for part in parts):
        raise HobbesConfigError("Paths in hobbes.config.ts must stay within the repo.")
    return "/".join(parts)


def _detect_repo(root: Path) -> dict[str, Any]:
    package_manager = _detect_package_manager(root)
    packages = []
    for package_path in _find_package_json_files(root):
        package = _read_json(package_path)
        if not isinstance(package, dict):
            continue
        cwd = package_path.parent.relative_to(root).as_posix()
        if cwd == ".":
            cwd = ""
        packages.append(
            {
                "cwd": cwd or ".",
                "name": package.get("name"),
                "scripts": package.get("scripts") or {},
                "dependencies": {
                    **(package.get("dependencies") or {}),
                    **(package.get("devDependencies") or {}),
                },
                "has_prisma_schema": (package_path.parent / "prisma" / "schema.prisma").exists(),
            }
        )
    return {
        "package_manager": package_manager,
        "packages": packages,
        "has_root_package_json": (root / "package.json").exists(),
        "has_prisma_schema": any(root.glob("**/prisma/schema.prisma")),
    }


def _scope_file_map(files: dict[str, str], *, root_dir: str | None) -> dict[str, str]:
    normalized_root = _normalize_relative_path(root_dir)
    scoped: dict[str, str] = {}
    for path, content in files.items():
        normalized_path = _normalize_relative_path(path)
        if not normalized_path:
            continue
        if normalized_root:
            prefix = f"{normalized_root}/"
            if not normalized_path.startswith(prefix):
                continue
            normalized_path = normalized_path[len(prefix):]
        scoped[normalized_path] = content
    return scoped


def _detect_repo_from_files(files: dict[str, str]) -> dict[str, Any]:
    package_manager = _detect_package_manager_from_files(files)
    packages = []
    for package_path in _find_package_json_file_paths(files):
        package = _read_json_content(files[package_path])
        if not isinstance(package, dict):
            continue
        cwd = package_path.rsplit("/", 1)[0] if "/" in package_path else "."
        packages.append(
            {
                "cwd": cwd,
                "name": package.get("name"),
                "scripts": package.get("scripts") or {},
                "dependencies": {
                    **(package.get("dependencies") or {}),
                    **(package.get("devDependencies") or {}),
                },
                "has_prisma_schema": _join_package_file(cwd, "prisma/schema.prisma") in files,
            }
        )
    return {
        "package_manager": package_manager,
        "packages": packages,
        "has_root_package_json": "package.json" in files,
        "has_prisma_schema": any(path.endswith("/prisma/schema.prisma") or path == "prisma/schema.prisma" for path in files),
    }


def _detect_package_manager(root: Path) -> str:
    for filename, manager in _PACKAGE_LOCKS:
        if (root / filename).exists():
            return manager
    return "npm"


def _detect_package_manager_from_files(files: dict[str, str]) -> str:
    for filename, manager in _PACKAGE_LOCKS:
        if filename in files:
            return manager
    return "npm"


def _find_package_json_files(root: Path) -> list[Path]:
    package_files: list[Path] = []
    for path in root.rglob("package.json"):
        if any(part in _SKIP_DIRS for part in path.relative_to(root).parts):
            continue
        package_files.append(path)
    return sorted(package_files, key=lambda path: len(path.relative_to(root).parts))


def _find_package_json_file_paths(files: dict[str, str]) -> list[str]:
    package_files = []
    for path in files:
        if not path.endswith("package.json"):
            continue
        if any(part in _SKIP_DIRS for part in path.split("/")):
            continue
        package_files.append(path)
    return sorted(package_files, key=lambda path: len(path.split("/")))


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _read_json_content(content: str) -> Any:
    try:
        return json.loads(content)
    except Exception:
        return None


def _join_package_file(cwd: str, filename: str) -> str:
    return filename if cwd == "." else f"{cwd}/{filename}"


def _infer_config_from_detection(detected: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    package_manager = str(detected.get("package_manager") or "npm")
    packages = list(detected.get("packages") or [])
    frontend = _pick_frontend_package(packages)
    backend = _pick_backend_package(packages, frontend)
    warnings: list[str] = []

    services: dict[str, dict[str, Any]] = {}
    if frontend:
        frontend_scripts = frontend.get("scripts") or {}
        services["frontend"] = {
            "command": _preferred_run_script_command(package_manager, frontend_scripts, ("dev", "start")),
            "port": 3000,
            "cwd": frontend["cwd"],
        }
    else:
        warnings.append("Could not confidently detect a Next.js/React frontend package.")

    if backend:
        backend_scripts = backend.get("scripts") or {}
        services["backend"] = {
            "command": _preferred_run_script_command(package_manager, backend_scripts, ("dev", "start")),
            "port": 8000,
            "cwd": backend["cwd"],
        }
    else:
        warnings.append("Could not confidently detect a separate Node backend package.")

    database = {
        "type": "postgres",
        "envVar": "DATABASE_URL",
        "migrate": _prisma_command(package_manager, "migrate deploy"),
    }
    seed = _pick_seed_script(package_manager, packages)
    if seed:
        database["seed"] = seed
    elif detected.get("has_prisma_schema"):
        warnings.append("Detected Prisma but no seed or seed:demo package script.")

    return (
        {
            "services": services,
            "database": database,
            "env": {
                "HOBBES_SANDBOX": "true",
                "NODE_ENV": "development",
            },
            "demo": {
                "loginUrl": "http://localhost:3000/login",
                "credentials": {
                    "email": DEFAULT_DEMO_EMAIL,
                    "password": DEFAULT_DEMO_PASSWORD,
                },
            },
        },
        warnings,
    )


def _pick_frontend_package(packages: list[dict[str, Any]]) -> dict[str, Any] | None:
    candidates = []
    for package in packages:
        deps = package.get("dependencies") or {}
        scripts = package.get("scripts") or {}
        cwd = str(package.get("cwd") or "")
        score = 0
        if "next" in deps:
            score += 5
        if "react" in deps:
            score += 3
        if "dev" in scripts or "start" in scripts:
            score += 1
        if cwd in {"apps/web", "web", "frontend", "client", "apps/frontend"}:
            score += 2
        if score >= 4:
            candidates.append((score, package))
    return max(candidates, key=lambda item: item[0])[1] if candidates else None


def _pick_backend_package(
    packages: list[dict[str, Any]],
    frontend: dict[str, Any] | None,
) -> dict[str, Any] | None:
    frontend_cwd = frontend.get("cwd") if frontend else None
    candidates = []
    backend_deps = {"express", "fastify", "koa", "hono", "@nestjs/core", "prisma", "@prisma/client"}
    for package in packages:
        if package.get("cwd") == frontend_cwd:
            continue
        deps = package.get("dependencies") or {}
        scripts = package.get("scripts") or {}
        cwd = str(package.get("cwd") or "")
        score = 0
        if backend_deps.intersection(deps.keys()):
            score += 4
        if "dev" in scripts or "start" in scripts:
            score += 1
        if cwd in {"apps/api", "api", "backend", "server", "apps/backend"}:
            score += 3
        if package.get("has_prisma_schema"):
            score += 2
        if score >= 4:
            candidates.append((score, package))
    return max(candidates, key=lambda item: item[0])[1] if candidates else None


def _run_script_command(package_manager: str, script: str) -> str:
    if package_manager == "yarn":
        return f"yarn {script}"
    return f"{package_manager} run {script}"


def _preferred_run_script_command(
    package_manager: str,
    scripts: dict[str, Any],
    script_names: tuple[str, ...],
) -> str:
    for script_name in script_names:
        if script_name in scripts:
            return _run_script_command(package_manager, script_name)
    return _run_script_command(package_manager, script_names[0])


def _prisma_command(package_manager: str, args: str) -> str:
    if package_manager == "pnpm":
        return f"pnpm exec prisma {args}"
    if package_manager == "yarn":
        return f"yarn prisma {args}"
    return f"npx prisma {args}"


def _pick_seed_script(package_manager: str, packages: list[dict[str, Any]]) -> str | None:
    for script_name in ("seed:demo", "seed"):
        if any(script_name in (package.get("scripts") or {}) for package in packages):
            return _run_script_command(package_manager, script_name)
    return None


def _normalize_package_manager(package_manager: str) -> str:
    normalized = package_manager.strip().lower()
    if normalized not in {"npm", "pnpm", "yarn"}:
        raise DaytonaSandboxError("package_manager must be one of: npm, pnpm, yarn.")
    return normalized


def _install_step(package_manager: str) -> dict[str, Any]:
    if package_manager == "pnpm":
        command = "corepack enable && pnpm install"
    elif package_manager == "yarn":
        command = "corepack enable && yarn install"
    else:
        command = "npm install"
    return {
        "name": "install dependencies",
        "command": command,
        "cwd": "app",
        "timeout_seconds": 1800,
    }


def _apply_same_origin_api_routing(
    *,
    env_vars: dict[str, str],
    setup_steps: list[dict[str, Any]],
    services: dict[str, Any],
) -> None:
    frontend = _pick_frontend_service(services)
    backend = _pick_backend_service(services, frontend)
    if not frontend or not backend:
        return

    backend_port = int(backend["port"])
    for env_name in _FRONTEND_API_ENV_VARS:
        current = env_vars.get(env_name)
        if current is None or _is_localhost_api_url(current, backend_port):
            env_vars[env_name] = "/api"

    setup_steps.insert(
        0,
        _frontend_api_routing_step(
            frontend_cwd=_join_repo_path(frontend.get("cwd")),
            backend_port=backend_port,
        ),
    )


def _pick_frontend_service(services: dict[str, Any]) -> dict[str, Any] | None:
    frontend = services.get("frontend")
    if frontend:
        return frontend
    for service in services.values():
        if service.get("primary") or service.get("preview"):
            return service
    return None


def _pick_backend_service(
    services: dict[str, Any],
    frontend: dict[str, Any] | None,
) -> dict[str, Any] | None:
    backend = services.get("backend")
    if backend:
        return backend
    for service in services.values():
        if service is frontend:
            continue
        if not service.get("preview", False):
            return service
    for service in services.values():
        if service is not frontend:
            return service
    return None


def _is_localhost_api_url(value: str, backend_port: int) -> bool:
    return bool(
        re.match(
            rf"^https?://(?:localhost|127\.0\.0\.1):{backend_port}(?:/.*)?$",
            value.strip(),
        )
    )


def _frontend_api_routing_step(*, frontend_cwd: str, backend_port: int) -> dict[str, Any]:
    script = rf"""
const fs = require("fs");
const path = require("path");

const frontendDir = process.cwd();
const backendPort = {backend_port};
const proxyTarget = `http://127.0.0.1:${{backendPort}}`;
const apiBase = "/api";
const skipDirs = new Set([".git", "node_modules", ".next", "dist", "build", "coverage"]);
const sourceExtensions = new Set([".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".env"]);

function exists(file) {{
  try {{
    return fs.existsSync(file);
  }} catch (_err) {{
    return false;
  }}
}}

function writeIfChanged(file, before, after, changed) {{
  if (before !== after) {{
    fs.writeFileSync(file, after);
    changed.push(path.relative(frontendDir, file) || path.basename(file));
  }}
}}

function patchViteConfig(changed) {{
  const candidates = ["vite.config.js", "vite.config.ts", "vite.config.mjs", "vite.config.cjs"];
  for (const candidate of candidates) {{
    const file = path.join(frontendDir, candidate);
    if (!exists(file)) continue;
    const before = fs.readFileSync(file, "utf8");
    if (/["']\/api["']\s*:/.test(before) || before.includes(`target: "${{proxyTarget}}"`) || before.includes(`target: '${{proxyTarget}}'`)) {{
      continue;
    }}
    let after = before;
    const proxy = `proxy: {{ "/api": {{ target: "${{proxyTarget}}", changeOrigin: true }} }},`;
    if (/server\s*:\s*\{{/.test(after)) {{
      after = after.replace(/server\s*:\s*\{{/, (match) => `${{match}}\n    ${{proxy}}`);
    }} else if (/defineConfig\s*\(\s*\{{/.test(after)) {{
      after = after.replace(/defineConfig\s*\(\s*\{{/, (match) => `${{match}}\n  server: {{ ${{proxy}} }},`);
    }} else if (/export\s+default\s+\{{/.test(after)) {{
      after = after.replace(/export\s+default\s+\{{/, (match) => `${{match}}\n  server: {{ ${{proxy}} }},`);
    }} else {{
      continue;
    }}
    writeIfChanged(file, before, after, changed);
  }}
}}

function walk(dir, files) {{
  for (const entry of fs.readdirSync(dir, {{ withFileTypes: true }})) {{
    if (skipDirs.has(entry.name)) continue;
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {{
      walk(full, files);
    }} else if (entry.isFile() && sourceExtensions.has(path.extname(entry.name))) {{
      files.push(full);
    }}
  }}
}}

function patchLocalhostApiReferences(changed) {{
  const files = [];
  walk(frontendDir, files);
  const localhostApi = new RegExp(`https?://(?:localhost|127\\.0\\.0\\.1):${{backendPort}}/api`, "g");
  const localhostRoot = new RegExp(`https?://(?:localhost|127\\.0\\.0\\.1):${{backendPort}}`, "g");
  for (const file of files) {{
    const stat = fs.statSync(file);
    if (stat.size > 1_000_000) continue;
    const before = fs.readFileSync(file, "utf8");
    let after = before.replace(localhostApi, apiBase).replace(localhostRoot, apiBase);
    writeIfChanged(file, before, after, changed);
  }}
}}

const changed = [];
patchLocalhostApiReferences(changed);
patchViteConfig(changed);
console.log(`hobbes frontend api routing configured; changed=${{changed.length ? changed.join(",") : "none"}}`);
""".strip()
    return {
        "name": "configure frontend api routing",
        "command": f"node -e {shlex.quote(script)}",
        "cwd": frontend_cwd,
        "timeout_seconds": 120,
    }


def _postgres_setup_step() -> dict[str, Any]:
    command = """
set -euo pipefail
if ! command -v psql >/dev/null 2>&1; then
  apt-get update
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends postgresql postgresql-contrib
fi
service postgresql start
su postgres -c "psql -tAc \\"SELECT 1 FROM pg_roles WHERE rolname='hobbes_demo'\\"" | grep -q 1 || su postgres -c "createuser hobbes_demo"
su postgres -c "psql -tAc \\"SELECT 1 FROM pg_database WHERE datname='hobbes_demo'\\"" | grep -q 1 || su postgres -c "createdb -O hobbes_demo hobbes_demo"
su postgres -c "psql -c \\"ALTER USER hobbes_demo WITH PASSWORD 'hobbes_demo';\\""
""".strip()
    return {
        "name": "provision postgres",
        "command": f"bash -lc {shlex.quote(command)}",
        "cwd": "app",
        "timeout_seconds": 120,
    }
def _database_command_cwd(config: dict[str, Any]) -> str:
    services = config.get("services") or {}
    backend = services.get("backend")
    if backend:
        return _join_repo_path(backend.get("cwd"))
    frontend = services.get("frontend")
    if frontend:
        return _join_repo_path(frontend.get("cwd"))
    return "app"


def _join_repo_path(cwd: Any) -> str:
    normalized = _normalize_relative_path(cwd)
    return "app" if not normalized else f"app/{normalized}"
