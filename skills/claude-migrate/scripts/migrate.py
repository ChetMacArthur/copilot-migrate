#!/usr/bin/env python3
"""Audit, plan, apply, verify, and undo a local Claude-to-Copilot migration."""

import argparse
import json
import os
import sys
from typing import Any, Dict, Sequence

import engine


def _common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--repo", default=os.getcwd(), help="Project root (default: current directory)")
    parser.add_argument(
        "--scope", choices=("all", "project", "personal"), default="all",
        help="Inspect project and/or personal customization (default: all)",
    )
    parser.add_argument(
        "--home", default=None,
        help="Use an alternate home directory; ignores CLAUDE_CONFIG_DIR and COPILOT_HOME",
    )
    parser.add_argument("--format", choices=("text", "json"), default="text", help="Output format")


def _categories(value: str) -> Sequence[str]:
    categories = tuple(item.strip() for item in value.split(",") if item.strip())
    if not categories or set(categories) - engine.CATEGORIES:
        raise argparse.ArgumentTypeError(
            "Use a comma-separated selection of instructions, skills, agents, commands, and mcp."
        )
    return categories


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Inspect Claude Code customizations and migrate supported items without overwriting existing files."
    )
    parser.add_argument("--version", action="version", version=engine.VERSION)
    commands = parser.add_subparsers(dest="command", required=True)

    audit = commands.add_parser("audit", help="Read-only inventory and compatibility guidance")
    _common(audit)

    plan = commands.add_parser("plan", help="Preview a migration without writing files")
    _common(plan)
    plan.add_argument(
        "--include", type=_categories, default=engine.DEFAULT_CATEGORIES,
        help="Comma-separated categories (default: instructions,skills)",
    )

    apply = commands.add_parser("apply", help="Apply a previously reviewed, unchanged plan")
    _common(apply)
    apply.add_argument("--include", type=_categories, default=engine.DEFAULT_CATEGORIES)
    apply.add_argument("--plan-id", required=True, help="Plan ID printed by the matching plan command")

    undo = commands.add_parser("undo", help="Undo unchanged migration outputs using a backup")
    _common(undo)
    undo.add_argument("--backup", required=True, help="Backup ID printed by apply")

    verify = commands.add_parser("verify", help="Run non-interactive Copilot discovery listings")
    _common(verify)
    verify.add_argument("--backup", default=None, help="Backup ID from apply, for targeted discovery checks")
    return parser


def _emit(data: Dict[str, Any], output_format: str, kind: str) -> None:
    if output_format == "json":
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return
    if kind == "audit":
        print("# Claude Code to Copilot audit\n")
        print("Scope: %s\n" % data["scope"])
        if data["findings"]:
            print("| Scope | Artifact | Count | Assessment |")
            print("| --- | --- | ---: | --- |")
            for item in data["findings"]:
                print("| {scope} | {artifact} | {count} | {status}: {guidance} |".format(**item))
        else:
            print("No supported Claude Code artifacts were found in the selected scope.")
    elif kind == "plan":
        print("Plan ID: %s" % data["plan_id"])
        print("Scope: %s; categories: %s" % (data["scope"], ", ".join(data["categories"])))
        if data["operations"]:
            print("\nProposed operations:")
            for operation in data["operations"]:
                print("- %s: %s (%s)" % (
                    operation["action"], operation["destination"], operation["description"]
                ))
        else:
            print("\nNo changes are proposed.")
    elif kind == "apply":
        print("Applied %d operation(s)." % data["applied"])
        if data["backup_id"]:
            print("Backup ID: %s" % data["backup_id"])
    elif kind == "undo":
        print("Undid %d operation(s). Backup retained: %s" % (data["undone"], data["backup_id"]))
    elif kind == "verify":
        print("Discovery status: %s" % data["status"])
        for check in data["checks"]:
            print("- %s" % check)
        if data.get("manual_checks"):
            print("\nManual verification:")
            for check in data["manual_checks"]:
                print("- %s" % check)
    if data.get("warnings"):
        print("\nManual review or errors:")
        for warning in data["warnings"]:
            print("- %s" % warning)
    if data.get("notice"):
        print("\n%s" % data["notice"])


def main(argv: Sequence[str] = ()) -> int:
    args = _parser().parse_args(argv if argv else None)
    try:
        context = engine.Context.create(args.repo, args.home, args.scope)
        if args.command == "audit":
            result = engine.audit(context)
        elif args.command == "plan":
            result = engine.plan_summary(engine.build_plan(context, args.include))
        elif args.command == "apply":
            result = engine.apply(engine.build_plan(context, args.include), args.plan_id)
        elif args.command == "undo":
            result = engine.undo(context, args.backup)
        else:
            result = engine.verify(context, args.backup)
        _emit(result, args.format, args.command)
        return 2 if (
            (args.command == "audit" and result.get("warnings"))
            or (args.command == "verify" and result["status"] != "passed")
        ) else 0
    except engine.MigrationError as exc:
        print("Migration error: %s" % exc, file=sys.stderr)
        return 2
    except OSError as exc:
        print("Migration I/O error: %s" % (exc.strerror or "I/O error"), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
