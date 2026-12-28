"""Local, conservative Claude Code customization migration."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import secrets
import shutil
import stat
import subprocess
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlsplit


VERSION = "0.1.0"
DEFAULT_CATEGORIES = ("instructions", "skills")
CATEGORIES = frozenset(("instructions", "skills", "agents", "commands", "mcp"))
MAX_FILE_BYTES = 16 * 1024 * 1024
SAFE_NAME = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
ENV_REFERENCE = re.compile(r"^\$\{[A-Za-z_][A-Za-z0-9_]*\}$")
BACKUP_ID = re.compile(r"^[0-9]{8}T[0-9]{6}Z-[a-f0-9]{8}$")


class MigrationError(Exception):
    """An actionable migration failure without raw configuration contents."""


@dataclass(frozen=True)
class Context:
    repo: Path
    home: Path
    claude: Path
    claude_user_config: Path
    copilot: Path
    scope: str

    @classmethod
    def create(cls, repo: str, home: Optional[str], scope: str) -> "Context":
        if os.name != "posix":
            raise MigrationError("Native Windows is not supported; use a WSL, macOS, or Linux environment.")
        repo_path = Path(repo).expanduser().resolve()
        if not repo_path.is_dir():
            raise MigrationError("The specified project directory does not exist.")
        if scope not in ("all", "project", "personal"):
            raise MigrationError("Scope must be all, project, or personal.")

        if home is not None:
            home_path = Path(home).expanduser().resolve()
            claude_path = home_path / ".claude"
            claude_user = home_path / ".claude.json"
            copilot_path = home_path / ".copilot"
        else:
            home_path = Path.home().resolve()
            custom_claude = os.environ.get("CLAUDE_CONFIG_DIR")
            claude_path = Path(custom_claude).expanduser().resolve() if custom_claude else home_path / ".claude"
            claude_user = claude_path / ".claude.json" if custom_claude else home_path / ".claude.json"
            custom_copilot = os.environ.get("COPILOT_HOME")
            copilot_path = Path(custom_copilot).expanduser().resolve() if custom_copilot else home_path / ".copilot"
        return cls(
            repo_path, home_path, claude_path.resolve(), claude_user,
            copilot_path.resolve(), scope,
        )

    def display(self, path: Path) -> str:
        for root, label in (
            (self.repo, "."),
            (self.claude, "$CLAUDE_CONFIG_DIR"),
            (self.copilot, "$COPILOT_HOME"),
            (self.home, "~"),
        ):
            try:
                relative = path.relative_to(root)
            except ValueError:
                continue
            return label if not relative.parts else label + "/" + relative.as_posix()
        return "<external path>"

    @property
    def project_enabled(self) -> bool:
        return self.scope in ("all", "project")

    @property
    def personal_enabled(self) -> bool:
        return self.scope in ("all", "personal")


@dataclass(frozen=True)
class Finding:
    scope: str
    artifact: str
    count: int
    status: str
    guidance: str


@dataclass
class Operation:
    kind: str
    target: Path
    root: str
    label: str
    before: str
    source: Path
    source_state: str
    content: Optional[bytes] = None
    link: Optional[str] = None
    mode: int = 0o600
    identifiers: Tuple[str, ...] = ()

    def after_state(self) -> str:
        if self.kind == "symlink":
            assert self.link is not None
            return "link:" + hashlib.sha256(os.fsencode(self.link)).hexdigest()
        assert self.content is not None
        return "file:%o:%s" % (self.mode, hashlib.sha256(self.content).hexdigest())

    def fingerprint(self) -> Dict[str, Any]:
        return {
            "kind": self.kind,
            "target": str(self.target),
            "root": self.root,
            "before": self.before,
            "after": self.after_state(),
            "source": str(self.source),
            "source_state": self.source_state,
            "identifiers": self.identifiers,
        }


@dataclass
class Plan:
    context: Context
    categories: Tuple[str, ...]
    operations: List[Operation] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    def identifier(self) -> str:
        data = {
            "version": VERSION,
            "scope": self.context.scope,
            "repo": str(self.context.repo),
            "copilot": str(self.context.copilot),
            "categories": sorted(self.categories),
            "operations": [operation.fingerprint() for operation in self.operations],
            "warnings": self.warnings,
        }
        return hashlib.sha256(json.dumps(data, sort_keys=True).encode("utf-8")).hexdigest()[:24]


def _exists(path: Path) -> bool:
    return os.path.lexists(str(path))


def _safe_source_path(path: Path, root: Path) -> bool:
    try:
        parts = path.relative_to(root).parts
    except ValueError:
        return False
    current = root
    for part in parts:
        current = current / part
        if current.is_symlink():
            return False
    return True


def _read_bytes(path: Path) -> bytes:
    try:
        flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(str(path), flags)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise MigrationError("A configuration path is not a regular file.")
            if info.st_size > MAX_FILE_BYTES:
                raise MigrationError("A configuration file exceeds the 16 MiB safety limit.")
            data = stream.read(MAX_FILE_BYTES + 1)
            if len(data) > MAX_FILE_BYTES:
                raise MigrationError("A configuration file exceeds the 16 MiB safety limit.")
            return data
    except OSError as exc:
        raise MigrationError("A configuration file could not be read: %s" % (exc.strerror or "I/O error")) from exc


def _read_text(path: Path) -> str:
    try:
        return _read_bytes(path).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise MigrationError("A configuration file is not valid UTF-8.") from exc


def _read_object(path: Path) -> Dict[str, Any]:
    try:
        value = json.loads(_read_text(path))
    except json.JSONDecodeError as exc:
        raise MigrationError("Invalid JSON at line %s in a configuration file." % exc.lineno) from exc
    if not isinstance(value, dict):
        raise MigrationError("A configuration file must contain a JSON object.")
    return value


def _state(path: Path) -> str:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return "absent"
    except OSError as exc:
        raise MigrationError("Cannot inspect a migration path: %s" % (exc.strerror or "I/O error")) from exc
    if stat.S_ISLNK(info.st_mode):
        return "link:" + hashlib.sha256(os.fsencode(os.readlink(path))).hexdigest()
    if stat.S_ISREG(info.st_mode):
        return "file:%o:%s" % (stat.S_IMODE(info.st_mode), hashlib.sha256(_read_bytes(path)).hexdigest())
    return "other"


def _source_state(path: Path) -> str:
    if path.is_symlink():
        return _state(path) + ":" + hashlib.sha256(_read_bytes(path)).hexdigest()
    return _state(path)


def _count_files(directory: Path, pattern: str) -> int:
    if not directory.is_dir():
        return 0
    try:
        return sum(1 for path in directory.rglob(pattern) if not path.is_symlink() and path.is_file())
    except OSError as exc:
        raise MigrationError("Cannot enumerate customization files: %s" % (exc.strerror or "I/O error")) from exc


def _count_safe_files(directory: Path, pattern: str, root: Path, warnings: List[str]) -> int:
    if not _safe_source_path(directory, root):
        message = "A customization directory is reached through a symbolic link; review it manually."
        if message not in warnings:
            warnings.append(message)
        return 0
    return _count_files(directory, pattern)


def _skill_directories(directory: Path, root: Path, warnings: List[str]) -> List[Path]:
    if not _safe_source_path(directory, root):
        message = "A customization directory is reached through a symbolic link; review it manually."
        if message not in warnings:
            warnings.append(message)
        return []
    if not directory.is_dir():
        return []
    try:
        result = []
        for path in sorted(directory.iterdir(), key=lambda item: item.name):
            if path.is_symlink() or (path.is_dir() and (path / "SKILL.md").is_symlink()):
                message = "A skill is reached through a symbolic link; review it manually."
                if message not in warnings:
                    warnings.append(message)
                continue
            if path.is_dir() and (path / "SKILL.md").is_file():
                result.append(path)
        return result
    except OSError as exc:
        raise MigrationError("Cannot enumerate skill directories: %s" % (exc.strerror or "I/O error")) from exc


def _settings_findings(
    context: Context, path: Path, scope: str, findings: List[Finding], warnings: List[str]
) -> None:
    display = context.display(path)
    root = context.repo if scope == "project" else context.claude
    if not _safe_source_path(path, root):
        warnings.append("%s is reached through a symbolic link; review it manually." % display)
        return
    if not _exists(path):
        return
    try:
        data = _read_object(path)
    except MigrationError as exc:
        warnings.append("%s: %s" % (display, exc))
        return
    if "hooks" in data:
        findings.append(Finding(
            scope, display + " hooks", 1, "review",
            "Project hooks may already load locally; verify event, matcher, payload and cloud behavior. "
            "Personal hooks require manual migration.",
        ))
    if "permissions" in data:
        findings.append(Finding(
            scope, display + " permissions", 1, "manual",
            "Do not assume Claude permission rules have equivalent Copilot enforcement; review deny rules first.",
        ))
    if "enabledPlugins" in data or "extraKnownMarketplaces" in data:
        findings.append(Finding(
            scope, display + " plugins", 1, "review",
            "Check marketplace access, individual plugin compatibility, and organization policy.",
        ))
    other_keys = set(data) - {"hooks", "permissions", "enabledPlugins", "extraKnownMarketplaces"}
    if other_keys:
        findings.append(Finding(
            scope, display + " other settings", len(other_keys), "manual",
            "Review model, environment, sandbox, and other settings separately; they are not copied.",
        ))


def audit(context: Context) -> Dict[str, Any]:
    findings: List[Finding] = []
    warnings: List[str] = []

    if context.project_enabled:
        for path in (
            context.repo / "AGENTS.md",
            context.repo / "CLAUDE.md",
            context.repo / ".claude" / "CLAUDE.md",
        ):
            if not _safe_source_path(path, context.repo):
                message = "A project instruction location is reached through a symbolic link; review it manually."
                if message not in warnings:
                    warnings.append(message)
            elif path.is_file():
                findings.append(Finding(
                    "project", context.display(path), 1, "reuse",
                    "Copilot CLI reads this instruction file. Confirm IDE and cloud scope before relying on it.",
                ))
        local_instructions = context.repo / "CLAUDE.local.md"
        if not _safe_source_path(local_instructions, context.repo):
            warnings.append("Project-local instructions are reached through a symbolic link; review them manually.")
        elif local_instructions.is_file():
            findings.append(Finding(
                "project", "./CLAUDE.local.md", 1, "manual",
                "Private project instructions are not copied; review them locally and keep them out of commits.",
            ))
        project = context.repo / ".claude"
        counts = (
            ("skills", len(_skill_directories(project / "skills", context.repo, warnings)), "reuse",
             "Project skills are supported; check each skill's tools and runtime-specific behavior."),
            ("agents", _count_safe_files(project / "agents", "*.md", context.repo, warnings), "review",
             "Simple agents can be proposed; tool restrictions and other frontmatter need manual review."),
            ("commands", _count_safe_files(project / "commands", "*.md", context.repo, warnings), "review",
             "Simple commands can be proposed as skills intended for explicit use; dynamic commands need manual review."),
            ("rules", _count_safe_files(project / "rules", "*.md", context.repo, warnings), "review",
             "Check path matching and discovery for each target client; no automatic rule conversion is performed."),
            ("output-styles", _count_safe_files(project / "output-styles", "*.md", context.repo, warnings), "manual",
             "Output styles are not translated; review and recreate their intent where supported."),
            ("workflows", _count_safe_files(project / "workflows", "*.js", context.repo, warnings), "manual",
             "Workflow scripts are not translated or executed; review each workflow separately."),
            ("agent-memory", _count_safe_files(project / "agent-memory", "MEMORY.md", context.repo, warnings), "manual",
             "Agent memory is not copied; selectively share safe context after review."),
        )
        for name, count, status, guidance in counts:
            if count:
                findings.append(Finding("project", ".claude/" + name, count, status, guidance))
        for directory in (".github", ".agents"):
            skill_path = context.repo / directory / "skills"
            count = len(_skill_directories(skill_path, context.repo, warnings))
            if count:
                findings.append(Finding(
                    "project", directory + "/skills", count, "reuse",
                    "Copilot CLI supports project skills here; verify the selected IDE harness, skill frontmatter, "
                    "and referenced resources.",
                ))
        for path in (context.repo / ".mcp.json", context.repo / ".github" / "mcp.json"):
            if not _safe_source_path(path, context.repo):
                warnings.append("A project MCP location is reached through a symbolic link; review it manually.")
            elif path.is_file():
                findings.append(Finding(
                    "project", context.display(path), 1, "reuse",
                    "Copilot CLI reads project MCP configuration; the VS Code Copilot harness reads workspace-root "
                    ".mcp.json. Review trust, credentials, and client-specific fields.",
                ))
        for name in ("settings.json", "settings.local.json"):
            _settings_findings(context, project / name, "project", findings, warnings)
        hooks = _count_safe_files(context.repo / ".github" / "hooks", "*.json", context.repo, warnings)
        if hooks:
            findings.append(Finding(
                "project", ".github/hooks", hooks, "review",
                "Existing hooks can run in multiple surfaces. Check for duplicate execution and cloud support.",
            ))

    if context.personal_enabled:
        instruction = context.claude / "CLAUDE.md"
        if not _safe_source_path(instruction, context.claude):
            warnings.append("Personal instructions are reached through a symbolic link; review them manually.")
        elif instruction.is_file():
            findings.append(Finding(
                "personal", "$CLAUDE_CONFIG_DIR/CLAUDE.md", 1, "migrate",
                "A new Copilot user instruction file can be proposed if it does not already exist. "
                "Relative @ imports require manual review.",
            ))
        counts = (
            ("skills", len(_skill_directories(context.claude / "skills", context.claude, warnings)), "migrate",
             "Personal skills can be linked into the Copilot user skills directory."),
            ("agents", _count_safe_files(context.claude / "agents", "*.md", context.claude, warnings), "review",
             "Only agents with simple name and description frontmatter can be proposed automatically."),
            ("commands", _count_safe_files(context.claude / "commands", "*.md", context.claude, warnings), "review",
             "Simple commands can be proposed as personal skills; dynamic commands require manual review."),
            ("rules", _count_safe_files(context.claude / "rules", "*.md", context.claude, warnings), "manual",
             "Personal rules are not copied; review matching behavior and migrate them separately."),
            ("output-styles", _count_safe_files(context.claude / "output-styles", "*.md", context.claude, warnings), "manual",
             "Output styles are not translated; review and recreate their intent where supported."),
            ("workflows", _count_safe_files(context.claude / "workflows", "*.js", context.claude, warnings), "manual",
             "Workflow scripts are not translated or executed; review each workflow separately."),
            ("agent-memory", _count_safe_files(context.claude / "agent-memory", "MEMORY.md", context.claude, warnings), "manual",
             "Agent memory is not copied; selectively share safe context after review."),
        )
        for name, count, status, guidance in counts:
            if count:
                findings.append(Finding("personal", "$CLAUDE_CONFIG_DIR/" + name, count, status, guidance))
        _settings_findings(context, context.claude / "settings.json", "personal", findings, warnings)
        plugins = context.claude / "plugins" / "installed_plugins.json"
        if _safe_source_path(plugins, context.claude) and plugins.is_file():
            findings.append(Finding(
                "personal", "$CLAUDE_CONFIG_DIR/plugins", 1, "manual",
                "Installed plugins are not copied; review each plugin's publisher, client support, and policy.",
            ))
        root = context.claude if _inside(context.claude_user_config, context.claude) else context.home
        config_safe = _safe_source_path(context.claude_user_config, root)
        if not config_safe:
            warnings.append("Personal Claude configuration is reached through a symbolic link; review it manually.")
        elif _exists(context.claude_user_config):
            try:
                user_data = _read_object(context.claude_user_config)
                servers = user_data.get("mcpServers", {})
                if not isinstance(servers, dict):
                    warnings.append("Personal MCP server configuration is not an object and needs manual review.")
                elif servers:
                    findings.append(Finding(
                        "personal", context.display(context.claude_user_config) + " personal MCP servers",
                        len(servers), "review",
                        "Compatible entries can be proposed for the Copilot user configuration; "
                        "servers with inline environment values or headers are skipped.",
                    ))
                projects = user_data.get("projects", {})
                if isinstance(projects, dict) and any(
                    isinstance(value, dict) and value.get("mcpServers") for value in projects.values()
                ):
                    findings.append(Finding(
                        "personal", context.display(context.claude_user_config) + " project-scoped MCP", 1, "manual",
                        "Project-scoped servers are not promoted into global Copilot configuration.",
                    ))
            except MigrationError as exc:
                warnings.append("Personal Claude configuration: %s" % exc)
        projects = context.claude / "projects"
        if _safe_source_path(projects, context.claude) and projects.is_dir():
            findings.append(Finding(
                "personal", "$CLAUDE_CONFIG_DIR/projects", 1, "manual",
                "Session history and auto-memory are not imported. Share selected context manually.",
            ))

    return {
        "version": VERSION,
        "scope": context.scope,
        "findings": [item.__dict__ for item in findings],
        "warnings": warnings,
        "notice": (
            "This is an inventory, not proof of equivalent behavior. No hooks or MCP servers were run; "
            "managed policy, credentials, model availability, and session history require separate review."
        ),
    }


def _slug(name: str) -> Optional[str]:
    value = name.lower().replace("_", "-")
    if len(value) > 48 or not SAFE_NAME.fullmatch(value):
        return None
    return value


def _relative_imports(text: str) -> bool:
    return bool(re.search(r"(?m)(?:^|[\s(])@[A-Za-z0-9._~/-]+", text))


def _simple_command(text: str) -> bool:
    if text.lstrip().startswith("---"):
        return False
    return not (_relative_imports(text) or re.search(r"\$(?:[A-Za-z_0-9]|\{)|!`", text))


def _simple_agent(text: str) -> Optional[Tuple[str, str, str]]:
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return None
    fields: Dict[str, str] = {}
    end = None
    for index, line in enumerate(lines[1:], 1):
        if line.strip() == "---":
            end = index
            break
        if not line.strip():
            continue
        match = re.fullmatch(r"(name|description):\s+([A-Za-z0-9][A-Za-z0-9 ,._/()'!?-]*)\s*\n?", line)
        if not match or match.group(1) in fields:
            return None
        fields[match.group(1)] = match.group(2).strip()
    if end is None or set(fields) != {"name", "description"} or not _slug(fields["name"]):
        return None
    return fields["name"], fields["description"], "".join(lines[end + 1:])


def _add_create(plan: Plan, target: Path, root: str, label: str, source: Path, content: bytes) -> None:
    if _exists(target):
        plan.warnings.append("%s already exists; it will not be overwritten." % plan.context.display(target))
        return
    plan.operations.append(Operation(
        "create", target, root, label, "absent", source, _source_state(source),
        content=content, mode=0o644 if root == "project" else 0o600,
    ))


def _add_link(plan: Plan, target: Path, source: Path) -> None:
    if _exists(target):
        plan.warnings.append("%s already exists; it will not be replaced." % plan.context.display(target))
        return
    plan.operations.append(Operation(
        "symlink", target, "personal", "Link an existing personal skill", "absent",
        source / "SKILL.md", _source_state(source / "SKILL.md"), link=str(source),
    ))


def _plan_instructions(plan: Plan) -> None:
    context = plan.context
    source = context.claude / "CLAUDE.md"
    if not context.personal_enabled:
        return
    if not _safe_source_path(source, context.claude):
        plan.warnings.append("Personal instructions are reached through a symbolic link; review them manually.")
        return
    if not source.is_file():
        return
    text = _read_text(source)
    if _relative_imports(text):
        plan.warnings.append("Personal instructions contain @ imports; migrate their references manually.")
        return
    _add_create(
        plan, context.copilot / "copilot-instructions.md", "personal",
        "Copy personal instructions without changing the source", source, text.encode("utf-8"),
    )


def _plan_skills(plan: Plan) -> None:
    context = plan.context
    if not context.personal_enabled:
        return
    for source in _skill_directories(context.claude / "skills", context.claude, plan.warnings):
        if not _safe_source_path(source / "SKILL.md", context.claude):
            plan.warnings.append("A personal skill is reached through a symbolic link; review it manually.")
            continue
        if not SAFE_NAME.fullmatch(source.name) or len(source.name) > 64:
            plan.warnings.append("A personal skill has an unsupported directory name; review it manually.")
            continue
        _add_link(plan, context.copilot / "skills" / source.name, source)


def _markdown_files(directory: Path, root: Path, plan: Plan) -> List[Path]:
    if not _safe_source_path(directory, root):
        plan.warnings.append("A customization directory is reached through a symbolic link; review it manually.")
        return []
    if not directory.is_dir():
        return []
    try:
        paths = sorted(directory.glob("*.md"))
        candidates = [path for path in paths if not path.is_symlink() and path.is_file()]
        files = [path for path in candidates if _safe_source_path(path, root)]
        if any(path.is_symlink() for path in paths) or len(files) != len(candidates):
            plan.warnings.append("A command or agent source is reached through a symbolic link; review it manually.")
        if _count_files(directory, "*.md") > len(candidates):
            plan.warnings.append("Nested commands or agents require manual migration to preserve their namespace.")
        return files
    except OSError as exc:
        raise MigrationError("Cannot enumerate customization files: %s" % (exc.strerror or "I/O error")) from exc


def _plan_commands(plan: Plan) -> None:
    context = plan.context
    initial_count = len(plan.operations)
    locations = []
    if context.project_enabled:
        locations.append((context.repo / ".claude" / "commands", context.repo / ".github" / "skills", "project"))
    if context.personal_enabled:
        locations.append((context.claude / "commands", context.copilot / "skills", "personal"))
    for source_dir, target_dir, root in locations:
        source_root = context.repo if root == "project" else context.claude
        for source in _markdown_files(source_dir, source_root, plan):
            slug = _slug(source.stem)
            body = _read_text(source)
            if not slug or not _simple_command(body):
                plan.warnings.append("A command has unsupported naming, frontmatter, or dynamic syntax; review it manually.")
                continue
            name = "migrated-" + slug
            if root == "project" and any(
                (context.repo / directory / name).exists()
                for directory in (".claude/skills", ".agents/skills")
            ):
                plan.warnings.append("A project skill already uses a proposed command name; review the conflict.")
                continue
            if _exists(target_dir / name):
                plan.warnings.append("A proposed command skill directory already exists; it will not be changed.")
                continue
            target = target_dir / name / "SKILL.md"
            content = (
                "---\nname: %s\ndescription: \"Run the migrated %s workflow when explicitly requested.\"\n"
                "---\n\n"
                "Follow this workflow only when the user explicitly requests `%s`. "
                "If it was loaded without such a request, ask for confirmation first.\n\n%s"
                % (name, slug, name, body)
            ).encode("utf-8")
            _add_create(plan, target, root, "Create a skill from a simple command", source, content)
    if len(plan.operations) > initial_count:
        plan.warnings.append(
            "Converted skills may be loaded automatically; explicit-invocation guidance is not an enforced permission."
        )


def _plan_agents(plan: Plan) -> None:
    context = plan.context
    locations = []
    if context.project_enabled:
        locations.append((context.repo / ".claude" / "agents", context.repo / ".github" / "agents", "project"))
    if context.personal_enabled:
        locations.append((context.claude / "agents", context.copilot / "agents", "personal"))
    for source_dir, target_dir, root in locations:
        source_root = context.repo if root == "project" else context.claude
        for source in _markdown_files(source_dir, source_root, plan):
            slug = _slug(source.stem)
            parsed = _simple_agent(_read_text(source))
            if not slug or not parsed:
                plan.warnings.append(
                    "An agent has unsupported frontmatter or naming; preserve its tool and permission restrictions manually."
                )
                continue
            _, description, body = parsed
            name = "migrated-" + slug
            target = target_dir / (name + ".agent.md")
            if _exists(target_dir / (name + ".md")):
                plan.warnings.append("An agent with the proposed ID already exists; review the conflict.")
                continue
            content = ("---\nname: %s\ndescription: %s\n---\n%s" % (name, description, body)).encode("utf-8")
            _add_create(plan, target, root, "Create a candidate from a simple agent", source, content)


def _safe_server(server: Any) -> bool:
    if not isinstance(server, dict):
        return False
    allowed = {"type", "command", "args", "env", "cwd", "url", "headers", "tools", "timeout"}
    if set(server) - allowed:
        return False
    transport = server.get("type", "stdio" if "command" in server else None)
    if transport not in ("stdio", "local", "http", "sse"):
        return False
    if transport in ("stdio", "local"):
        if "url" in server or "headers" in server:
            return False
        if not isinstance(server.get("command"), str) or not server["command"]:
            return False
        if "args" in server and (
            not isinstance(server["args"], list) or not all(isinstance(arg, str) for arg in server["args"])
        ):
            return False
    else:
        if any(key in server for key in ("command", "args", "cwd", "env")):
            return False
        if not isinstance(server.get("url"), str):
            return False
        try:
            url = urlsplit(server["url"])
            hostname = url.hostname
            _ = url.port
        except ValueError:
            return False
        if url.scheme not in ("https", "http") or not hostname or url.username or url.password or url.query or url.fragment:
            return False
        if url.scheme == "http" and hostname not in ("localhost", "127.0.0.1", "::1"):
            return False
    for key in ("env", "headers"):
        values = server.get(key, {})
        if not isinstance(values, dict) or not all(
            isinstance(name, str) and isinstance(value, str) and ENV_REFERENCE.fullmatch(value)
            for name, value in values.items()
        ):
            return False
    if "cwd" in server and not isinstance(server["cwd"], str):
        return False
    if "tools" in server and (
        not isinstance(server["tools"], list) or not all(isinstance(value, str) for value in server["tools"])
    ):
        return False
    if "timeout" in server:
        timeout = server["timeout"]
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
            return False
    if re.search(r"(?i)(?:token|password|secret|api[-_]?key|authorization|bearer)", server.get("command", "")):
        return False
    for arg in server.get("args", []):
        if re.search(r"(?i)(?:token|password|secret|api[-_]?key|authorization|bearer|://[^\s]*\?)", arg):
            return False
    return True


def _plan_mcp(plan: Plan) -> None:
    context = plan.context
    source = context.claude_user_config
    if not context.personal_enabled:
        return
    source_root = context.claude if _inside(source, context.claude) else context.home
    if not _safe_source_path(source, source_root):
        plan.warnings.append("Personal Claude configuration is reached through a symbolic link; review it manually.")
        return
    if not _exists(source):
        return
    config = _read_object(source)
    servers = config.get("mcpServers", {})
    if not isinstance(servers, dict):
        raise MigrationError("Personal Claude MCP servers must be an object.")
    if not servers:
        return
    target = context.copilot / "mcp-config.json"
    target_state = _state(target)
    if target_state not in ("absent",) and not target_state.startswith("file:"):
        plan.warnings.append("The Copilot MCP configuration is not a regular file; it will not be changed.")
        return
    existing = {} if target_state == "absent" else _read_object(target)
    target_servers = existing.get("mcpServers", {})
    if not isinstance(target_servers, dict):
        raise MigrationError("Existing Copilot MCP servers must be an object.")
    merged = dict(target_servers)
    added = []
    wildcard_tools = 0
    skipped = 0
    collisions = 0
    for name in sorted(servers):
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9._-]+", name) or not _safe_server(servers[name]):
            skipped += 1
            continue
        if name in merged:
            collisions += 1
            continue
        value = dict(servers[name])
        value.setdefault("tools", ["*"])
        if "*" in value["tools"]:
            wildcard_tools += 1
        merged[name] = value
        added.append(name)
    if skipped:
        plan.warnings.append(
            "%d personal MCP server(s) use unsupported fields, possible credentials, or non-portable values; "
            "configure them manually." % skipped
        )
    if collisions:
        plan.warnings.append("%d personal MCP server name(s) already exist in Copilot and were not replaced." % collisions)
    if wildcard_tools:
        plan.warnings.append(
            "%d proposed MCP server(s) expose all available tools; review actions and approval policies." % wildcard_tools
        )
    if len(merged) == len(target_servers):
        return
    existing["mcpServers"] = merged
    content = (json.dumps(existing, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    plan.operations.append(Operation(
        "create" if target_state == "absent" else "update", target, "personal",
        "Merge compatible personal MCP servers into private user configuration",
        target_state, source, _source_state(source), content=content, identifiers=tuple(added),
    ))


def _inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def build_plan(context: Context, categories: Sequence[str]) -> Plan:
    unknown = set(categories) - CATEGORIES
    if not categories or unknown:
        raise MigrationError("Choose one or more valid migration categories.")
    plan = Plan(context, tuple(sorted(set(categories))))
    if _inside(context.copilot, context.repo):
        raise MigrationError(
            "The Copilot user configuration is inside the project directory; "
            "refusing to place personal configuration or backups in the project."
        )
    if "instructions" in categories:
        _plan_instructions(plan)
    if "skills" in categories:
        _plan_skills(plan)
    if "agents" in categories:
        _plan_agents(plan)
    if "commands" in categories:
        _plan_commands(plan)
    if "mcp" in categories:
        _plan_mcp(plan)
    plan.operations.sort(key=lambda operation: str(operation.target))
    for index, operation in enumerate(plan.operations):
        for other in plan.operations[index + 1:]:
            if _inside(other.target, operation.target) or _inside(operation.target, other.target):
                raise MigrationError("Migration candidates have overlapping destinations; resolve the conflict manually.")
    return plan


def plan_summary(plan: Plan) -> Dict[str, Any]:
    return {
        "version": VERSION,
        "plan_id": plan.identifier(),
        "scope": plan.context.scope,
        "categories": list(plan.categories),
        "operations": [
            {
                "action": operation.kind,
                "destination": plan.context.display(operation.target),
                "description": operation.label,
            }
            for operation in plan.operations
        ],
        "warnings": plan.warnings,
        "notice": (
            "Contents and credentials are not displayed. Review source files locally. "
            "Hooks, permission rules, managed policy, and session history are not automatically migrated."
        ),
    }


def _check_destination(context: Context, target: Path, root_name: str) -> None:
    root = context.repo if root_name == "project" else context.copilot
    if not _inside(target, root) or target == root:
        raise MigrationError("A destination is outside its allowed migration scope.")
    current = root
    for part in target.relative_to(root).parts[:-1]:
        current = current / part
        if current.is_symlink():
            raise MigrationError("A destination directory is a symbolic link; resolve it manually.")
        if _exists(current) and not current.is_dir():
            raise MigrationError("A destination parent is not a directory.")


def _write_new(path: Path, content: bytes, mode: int) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(str(path), flags, mode)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), mode)
            if stat.S_IMODE(os.fstat(stream.fileno()).st_mode) != mode:
                raise MigrationError("The filesystem cannot enforce the required file permissions.")
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        try:
            path.unlink()
        except OSError:
            pass
        raise


def _replace_file(path: Path, content: bytes, mode: int) -> None:
    fd, temporary = tempfile.mkstemp(prefix=".copilot-migrate-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), mode)
            if stat.S_IMODE(os.fstat(stream.fileno()).st_mode) != mode:
                raise MigrationError("The filesystem cannot enforce the required file permissions.")
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, str(path))
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _create_backup_dir(context: Context) -> Tuple[str, Path]:
    root = context.copilot / "claude-migrate" / "backups"
    _check_destination(context, root / "placeholder", "personal")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    identifier = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(4)
    destination = root / identifier
    destination.mkdir(mode=0o700)
    if stat.S_IMODE(destination.stat().st_mode) & 0o077:
        destination.rmdir()
        raise MigrationError("The filesystem cannot keep the backup directory private.")
    return identifier, destination


def apply(plan: Plan, expected_id: str) -> Dict[str, Any]:
    if plan.identifier() != expected_id:
        raise MigrationError("The plan changed or the plan ID is incorrect. Run plan again before applying.")
    if not plan.operations:
        return {"applied": 0, "backup_id": None, "warnings": plan.warnings}

    for operation in plan.operations:
        _check_destination(plan.context, operation.target, operation.root)
        if _state(operation.target) != operation.before or _source_state(operation.source) != operation.source_state:
            raise MigrationError("A source or destination changed after planning. Run plan again.")
    identifier, backup_dir = _create_backup_dir(plan.context)
    entries = []
    for index, operation in enumerate(plan.operations):
        backup_name = None
        if operation.kind == "update":
            backup_name = "%d.bin" % index
            _write_new(backup_dir / backup_name, _read_bytes(operation.target), 0o600)
        entries.append({
            "kind": operation.kind,
            "target": str(operation.target),
            "root": operation.root,
            "before": operation.before,
            "after": operation.after_state(),
            "backup": backup_name,
            "identifiers": list(operation.identifiers),
        })
    manifest = {
        "version": 1,
        "repo": str(plan.context.repo),
        "copilot": str(plan.context.copilot),
        "operations": entries,
    }
    _write_new(backup_dir / "manifest.json", (json.dumps(manifest, indent=2) + "\n").encode("utf-8"), 0o600)

    completed = 0
    try:
        for operation in plan.operations:
            _check_destination(plan.context, operation.target, operation.root)
            if _state(operation.target) != operation.before or _source_state(operation.source) != operation.source_state:
                raise MigrationError("A source or destination changed while applying the migration.")
            operation.target.parent.mkdir(mode=0o700 if operation.root == "personal" else 0o755, parents=True, exist_ok=True)
            _check_destination(plan.context, operation.target, operation.root)
            if operation.kind == "symlink":
                assert operation.link is not None
                os.symlink(operation.link, operation.target, target_is_directory=True)
            elif operation.kind == "create":
                assert operation.content is not None
                _write_new(operation.target, operation.content, operation.mode)
            else:
                assert operation.content is not None
                _replace_file(operation.target, operation.content, operation.mode)
            completed += 1
    except (OSError, MigrationError) as exc:
        reason = exc.strerror if isinstance(exc, OSError) else str(exc)
        raise MigrationError(
            "Applied %d of %d operations before an error (%s). Use undo with backup ID %s; "
            "do not discard the backup." % (completed, len(plan.operations), reason or "I/O error", identifier)
        ) from exc
    return {"applied": completed, "backup_id": identifier, "warnings": plan.warnings}


def _allowed_undo_target(context: Context, target: Path, root: str) -> bool:
    base = context.repo if root == "project" else context.copilot
    if ".." in target.parts or not target.is_absolute() or not _inside(target, base):
        return False
    parts = target.relative_to(base).parts
    if root == "personal":
        if parts in (("copilot-instructions.md",), ("mcp-config.json",)):
            return True
        if len(parts) == 2 and parts[0] == "skills" and SAFE_NAME.fullmatch(parts[1]):
            return True
        if len(parts) == 3 and parts[0] == "skills" and SAFE_NAME.fullmatch(parts[1]) and parts[2] == "SKILL.md":
            return True
        return len(parts) == 2 and parts[0] == "agents" and parts[1].endswith(".agent.md")
    if len(parts) == 4 and parts[:2] == (".github", "skills") and SAFE_NAME.fullmatch(parts[2]):
        return parts[3] == "SKILL.md"
    return len(parts) == 3 and parts[:2] == (".github", "agents") and parts[2].endswith(".agent.md")


def _read_manifest(context: Context, identifier: str) -> Tuple[Path, List[Dict[str, Any]]]:
    if not BACKUP_ID.fullmatch(identifier):
        raise MigrationError("Invalid backup ID.")
    backup_dir = context.copilot / "claude-migrate" / "backups" / identifier
    _check_destination(context, backup_dir / "manifest.json", "personal")
    manifest_path = backup_dir / "manifest.json"
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise MigrationError("The backup manifest is missing or is a symbolic link.")
    manifest = _read_object(manifest_path)
    if manifest.get("version") != 1 or manifest.get("repo") != str(context.repo) or manifest.get("copilot") != str(context.copilot):
        raise MigrationError("The backup does not belong to this project and Copilot configuration.")
    entries = manifest.get("operations")
    if not isinstance(entries, list):
        raise MigrationError("Invalid backup manifest.")
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("root") not in ("project", "personal"):
            raise MigrationError("Invalid backup operation.")
        if not isinstance(entry.get("target"), str):
            raise MigrationError("Invalid backup destination.")
        target = Path(entry.get("target", ""))
        root = entry["root"]
        if not _allowed_undo_target(context, target, root):
            raise MigrationError("A backup target is outside the permitted migration paths.")
        _check_destination(context, target, root)
    return backup_dir, entries


def undo(context: Context, identifier: str) -> Dict[str, Any]:
    backup_dir, entries = _read_manifest(context, identifier)
    prepared = []
    for entry in entries:
        target = Path(entry["target"])
        before, after = entry.get("before"), entry.get("after")
        current = _state(target)
        if current == before:
            continue
        if current != after:
            raise MigrationError("A migrated file changed after apply; nothing was undone. Review it manually.")
        backup_name = entry.get("backup")
        backup_path = None
        if entry.get("kind") == "update":
            if not isinstance(backup_name, str) or not re.fullmatch(r"[0-9]+\.bin", backup_name):
                raise MigrationError("Invalid backup file reference.")
            backup_path = backup_dir / backup_name
            if backup_path.is_symlink() or not backup_path.is_file():
                raise MigrationError("A backup file is missing or is a symbolic link.")
            saved = _read_bytes(backup_path)
            before_parts = str(before).split(":", 2)
            if len(before_parts) != 3 or before_parts[0] != "file" or hashlib.sha256(saved).hexdigest() != before_parts[2]:
                raise MigrationError("A backup file does not match the recorded original.")
        elif entry.get("kind") not in ("create", "symlink") or before != "absent":
            raise MigrationError("Invalid backup operation.")
        prepared.append((entry, target, backup_path))

    restored = 0
    for entry, target, backup_path in reversed(prepared):
        if _state(target) != entry["after"]:
            raise MigrationError("A migrated file changed during undo; inspect the backup before continuing.")
        if backup_path is None:
            target.unlink()
        else:
            original_mode = int(entry["before"].split(":", 2)[1], 8)
            _replace_file(target, _read_bytes(backup_path), original_mode)
        restored += 1
    return {"undone": restored, "backup_id": identifier}


def verify(context: Context, identifier: Optional[str] = None) -> Dict[str, Any]:
    entries: List[Dict[str, Any]] = []
    if identifier:
        _, entries = _read_manifest(context, identifier)
    executable = shutil.which("copilot")
    if not executable:
        return {
            "status": "incomplete",
            "checks": [],
            "warnings": ["Copilot CLI was not found on PATH; install it and verify discovery manually."],
            "manual_checks": [],
        }
    env = os.environ.copy()
    env["HOME"] = str(context.home)
    env["COPILOT_HOME"] = str(context.copilot)
    env["COPILOT_AUTO_UPDATE"] = "false"
    checks = []
    warnings = []
    manual_checks = []
    targeted_complete = bool(identifier and entries)
    listings: Dict[str, Any] = {}
    for label, command in (
        ("instructions", ["instruction", "list", "--json"]),
        ("skills", ["skill", "list", "--json"]),
        ("MCP configuration", ["mcp", "list", "--json"]),
    ):
        try:
            result = subprocess.run(
                [executable] + command, cwd=str(context.repo), env=env,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30, check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            warnings.append("%s discovery did not run: %s." % (label, type(exc).__name__))
            continue
        if result.returncode:
            warnings.append("%s discovery failed with exit status %d." % (label, result.returncode))
            continue
        try:
            parsed = json.loads(result.stdout)
        except (json.JSONDecodeError, UnicodeDecodeError):
            warnings.append("%s discovery did not return valid JSON." % label)
            continue
        if (label in ("instructions", "skills") and not isinstance(parsed, list)) or (
            label == "MCP configuration"
            and (not isinstance(parsed, dict) or not isinstance(parsed.get("mcpServers"), dict))
        ):
            warnings.append("%s discovery returned an unexpected format." % label)
            continue
        listings[label] = parsed
        checks.append(label + " listing returned valid JSON")

    if not identifier:
        manual_checks.append("Run verify with the backup ID from apply to compare the migrated items.")
    elif not entries:
        manual_checks.append("The backup contains no migration items to compare.")
    else:
        expected = {"instructions": 0, "skills": 0, "MCP configuration": 0}
        matched = {"instructions": 0, "skills": 0, "MCP configuration": 0}
        agents = 0
        for entry in entries:
            target = Path(entry["target"])
            if _state(target) != entry.get("after"):
                warnings.append("A migrated destination is missing or changed; review it before relying on verification.")
                continue
            if target == context.copilot / "copilot-instructions.md":
                expected["instructions"] += 1
                for item in listings.get("instructions", []):
                    if not isinstance(item, dict) or not isinstance(item.get("sourcePath"), str):
                        continue
                    source_path = Path(item["sourcePath"])
                    if not source_path.is_absolute():
                        source_path = context.repo / source_path
                    if source_path.resolve() == target.resolve() and item.get("defaultDisabled") is False:
                        matched["instructions"] += 1
                        break
            elif target == context.copilot / "mcp-config.json":
                names = entry.get("identifiers")
                if not isinstance(names, list) or not all(isinstance(name, str) for name in names) or not names:
                    manual_checks.append("Check migrated MCP servers in a live session; the backup has no server list.")
                    targeted_complete = False
                    continue
                available = listings.get("MCP configuration", {}).get("mcpServers", {})
                for name in names:
                    expected["MCP configuration"] += 1
                    server = available.get(name, {})
                    if isinstance(server, dict) and server.get("source") == "user" and server.get("enabled") is True:
                        matched["MCP configuration"] += 1
            elif target.name.endswith(".agent.md"):
                agents += 1
            else:
                skill_directory = target.parent if target.name == "SKILL.md" else target
                expected["skills"] += 1
                for item in listings.get("skills", []):
                    if not isinstance(item, dict) or not isinstance(item.get("path"), str):
                        continue
                    if Path(item["path"]).resolve() == skill_directory.resolve() and item.get("enabled") is True:
                        matched["skills"] += 1
                        break
        for label in expected:
            if expected[label]:
                status = "listed and not disabled by default" if label == "instructions" else "listed and enabled"
                checks.append("%s: %d of %d migrated item(s) %s" % (
                    label, matched[label], expected[label], status
                ))
                if matched[label] != expected[label]:
                    warnings.append("Some migrated %s were not %s." % (label, status))
        if agents:
            manual_checks.append(
                "%d custom agent(s) require a live session: open /agent and test their behavior." % agents
            )
            targeted_complete = False
    manual_checks.append("Test hook behavior, MCP authentication, and a representative task separately.")
    return {
        "status": "failed" if warnings else ("passed" if targeted_complete else "incomplete"),
        "checks": checks,
        "warnings": warnings,
        "manual_checks": manual_checks,
        "notice": (
            "Discovery is not a behavior or security-equivalence test. "
            "No hook was executed and no MCP connection or model request was tested."
        ),
    }
