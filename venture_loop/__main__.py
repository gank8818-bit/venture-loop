"""Venture Loop command-line entrypoint."""
from __future__ import annotations

import argparse
import json
import os
import re
import signal
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path

from . import __version__
from .adapter import AdapterFailure, CommandAdapter
from .config import ConfigError, Workflow
from .engine import Engine, date_at, parse_date, plan
from .fixture import FixtureAdapter
from .report import detail, pinned, status
from .state import Busy, State, StateError, leader, prepare_root

DEFAULT_WORKFLOW = Path(__file__).resolve().parents[1] / "workflow.toml"


def emit(data: dict) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False), flush=True)


def arguments(argv=None):
    parser = argparse.ArgumentParser(prog="python3 -m venture_loop", description="Persistent agent loops and a portable seven-day studio runner")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--workflow", type=Path, default=DEFAULT_WORKFLOW, help="workflow TOML")
    parser.add_argument("--state", type=Path, default=Path(os.environ.get("VENTURE_LOOP_STATE", ".venture-loop")), help="private journal/work directory")
    parser.add_argument("--commands", type=Path, help="reviewed external-action TOML (configured runs only)")
    sub = parser.add_subparsers(required=True, dest="cmd")
    sub.add_parser("loops", help="create and resume independent agent workflows; put loops first")
    sub.add_parser("validate", help="validate workflow and optional command mapping without executing it")
    graph = sub.add_parser("graph", help="show workflow nodes, routes and caps")
    graph.add_argument("--json", action="store_true")
    schedule = sub.add_parser("plan", help="print schedule for a prospective seven-day campaign")
    schedule.add_argument("--start", required=True, metavar="YYYY-MM-DD")
    schedule.add_argument("--json", action="store_true")
    start = sub.add_parser("start", help="enroll one future campaign; no actions dispatched")
    start.add_argument("--mode", choices=("fixture", "configured"), required=True)
    start.add_argument("--date", required=True, metavar="YYYY-MM-DD")
    tick = sub.add_parser("tick", help="run only currently due work once")
    tick.add_argument("--at", help="simulated timestamp with offset, fixture mode only")
    overview = sub.add_parser("status", help="read status without scheduling anything")
    overview.add_argument("--json", action="store_true")
    overview.add_argument("--run", help="read one run by its exact id")
    daemon = sub.add_parser("serve", help="serve the read-only dashboard on loopback")
    daemon.add_argument("--port", type=int, default=8787)
    demo = sub.add_parser("demo", help="rehearse all seven days against an unused fixture journal")
    demo.add_argument("--start", default="2030-01-07", metavar="YYYY-MM-DD")
    sub.add_parser("stop", help="set this studio's persisted STOP latch")
    unstop = sub.add_parser("unstop", help="clear the studio STOP latch, never the desktop STOP")
    unstop.add_argument("--confirm", action="store_true", required=True)
    ack = sub.add_parser("acknowledge", help="record external reconciliation of uncertain work, without replay")
    ack.add_argument("--run", required=True)
    ack.add_argument("--note", required=True, help="short factual explanation; journal retains its digest only")
    return parser.parse_args(argv)


def state_path(path: Path) -> Path:
    if path.is_symlink():
        raise StateError("State directory must not be a symlink")
    return path.resolve()


def _adapter(path: Path | None, workflow: Workflow) -> CommandAdapter:
    if path is None:
        raise StateError("Configured mode requires an explicit --commands TOML")
    adapter = CommandAdapter.from_file(path)
    extra = set(adapter.actions) - workflow.action_names()
    if extra:
        raise StateError("Command mapping contains actions outside the workflow: " + ", ".join(sorted(extra)))
    return adapter


def _fixture_timestamp(value: str, workflow: Workflow) -> datetime:
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is None:
            raise ValueError
        return stamp.astimezone(workflow.zone)
    except ValueError as exc:
        raise StateError("--at needs a timestamp with offset, e.g. 2030-01-07T07:20:00+08:00") from exc


def do(args) -> int:
    cmd = args.cmd
    root = state_path(args.state)
    if cmd == "stop":
        prepare_root(root)
        latch = root / "STOP"
        try:
            descriptor = os.open(latch, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(descriptor, "w") as f:
                f.write("Venture Loop STOP\n")
        emit({"stop": True})
        return 0
    if cmd == "unstop":
        with leader(root):
            latch = root / "STOP"
            if latch.is_symlink() or latch.resolve() != root / "STOP" or (latch.exists() and not latch.is_file()):
                raise StateError("Unexpected STOP path; inspect it manually")
            latch.unlink(missing_ok=True)
        emit({"stop": False, "note": "Held or uncertain work is not replayed"})
        return 0
    if cmd == "acknowledge":
        if not re.fullmatch(r"[a-f0-9]{32}", args.run) or not 8 <= len(args.note.strip()) <= 500:
            raise StateError("Use an exact run id and a note of 8–500 characters after external reconciliation")
        with leader(root), State(root, writable=True) as state:
            state.acknowledge(args.run, datetime.now().astimezone().isoformat(), args.note.strip())
        emit({"run": args.run, "reconciled": True, "replayed": False})
        return 0
    # A running campaign uses its exact stored source even if an editor is changing the next one.
    workflow = None if cmd == "tick" else Workflow.from_file(args.workflow)
    if cmd == "validate":
        adapter = _adapter(args.commands, workflow) if args.commands else None
        sizes = {k: len(v["nodes"]) for k, v in workflow.lanes.items()}
        data = {"valid": True, "workflow_hash": workflow.digest, "nodes": sizes,
                "architectures": list(workflow.architectures), "delivery": workflow.delivery,
                "minimum_macos": workflow.minimum_macos,
                "required_actions_for_full_run": sorted(workflow.action_names())}
        if adapter is not None:
            data.update(commands_hash=adapter.digest, unmapped_actions=sorted(workflow.action_names() - set(adapter.actions)))
        emit(data)
    elif cmd == "graph":
        graph = workflow.projection()
        if args.json:
            emit(graph)
        else:
            for lane, graph_lane in graph["lanes"].items():
                print(f"\n{graph_lane['label']} [{lane}] · start at {graph_lane['start']}")
                for node in graph_lane["nodes"]:
                    edges = node.get("next") or ", ".join(f"{choice}: {dest}" for choice, dest in node["routes"].items())
                    print(f"  {node['id']:<23} → {edges}")
    elif cmd == "plan":
        schedule = plan(workflow, parse_date(args.start))
        if args.json:
            emit(schedule)
        else:
            print(f"{workflow.studio} · {workflow.timezone}\nShortlist: {schedule['shortlist_at']} → {schedule['shortlist_cutoff']}")
            for day in schedule["days"]:
                print(f"Day {day['day']}  {day['date']}  {day['theme']}  |  {workflow.schedule['brief']} brief, "
                      f"{workflow.schedule['creation']} build, ≥{workflow.schedule['video_not_before']} {day['video_format'].replace('_', ' ')}")
    elif cmd == "status":
        data = detail(root, workflow, args.run) if args.run else status(root, workflow)
        if data is None:
            raise StateError("No run with that exact id")
        if args.json or args.run:
            emit(data)
        else:
            print(f"{data['studio']} · {data['mode'] or 'no campaign'} · {data['timezone']}" + (" · STOP" if data["stop"] else ""))
            for run in data["runs"][:24]:
                print(f"{run['date']}  Day {run['day']}  {run['lane']:<9}  {run['status']:<17}  "
                      f"{run['current_node'] or '—'}  {run['reason'] or ''}".rstrip())
    elif cmd == "serve":
        if not 1024 <= args.port <= 65535:
            raise StateError("Choose a loopback port between 1024 and 65535")
        from .dashboard import serve
        serve(lambda: status(root, workflow), lambda run_id: detail(root, workflow, run_id), args.port)
    elif cmd == "start":
        if workflow.rehearsal_subject is not None:
            raise StateError("The explicit test subject is restricted to the manual first-boot rehearsal")
        start = parse_date(args.date)
        adapter = _adapter(args.commands, workflow) if args.mode == "configured" else None
        if args.mode == "fixture" and args.commands:
            raise StateError("Fixture mode never uses external commands")
        now = datetime.now(workflow.zone)
        if args.mode == "configured" and start <= now.date():
            raise StateError("Configured campaigns must be enrolled for a future day before Discovery cutoff")
        with leader(root), State(root, writable=True) as state:
            campaign = state.start_campaign(start.isoformat(), args.mode, workflow, adapter.digest if adapter else None, now.isoformat())
        emit({"id": campaign["id"], "start": campaign["start"], "mode": campaign["mode"], "dispatched": False,
              "workflow_hash": workflow.digest, "unmapped_actions": sorted(workflow.action_names() - set(adapter.actions)) if adapter else []})
    elif cmd == "tick":
        with leader(root), State(root, writable=True) as state:
            campaign = state.active()
            if campaign is None:
                emit({"state": "no_campaign"})
                return 0
            if state.stopped():
                emit({"state": "stopped", "campaign": campaign["id"]})
                return 0
            workflow = pinned(campaign, workflow)
            clock = None
            if campaign["mode"] == "fixture":
                if args.commands:
                    raise StateError("Fixture mode never uses external commands")
                adapter = FixtureAdapter()
                if args.at:
                    simulated = _fixture_timestamp(args.at, workflow)
                    clock = lambda: simulated
            else:
                if args.at:
                    raise StateError("Cannot backdate or simulate a configured tick")
                adapter = _adapter(args.commands, workflow)
                if adapter.digest != campaign["commands_hash"]:
                    raise StateError("Command mapping drifted; restore the pinned mapping. No work dispatched.")
            emit(Engine(state, campaign, workflow, adapter, clock).tick())
    elif cmd == "demo":
        if args.commands:
            raise StateError("Demo is offline; remove --commands")
        start = parse_date(args.start)
        with leader(root), State(root, writable=True) as state:
            if state.one("SELECT 1 FROM campaigns LIMIT 1"):
                raise StateError("Use a new --state directory for the demo; existing state is not overwritten")
            when = date_at(start - timedelta(days=1), workflow.schedule["shortlist"], workflow)
            campaign = state.start_campaign(start.isoformat(), "fixture", workflow, None, when.isoformat())
            engine = Engine(state, campaign, workflow, FixtureAdapter(), lambda: when)
            engine.tick()
            for number in range(7):
                on = start + timedelta(days=number)
                for key in ("brief", "creation", "video_not_before"):
                    when = date_at(on, workflow.schedule[key], workflow)
                    engine.tick()
            totals = state.rows("SELECT lane,status,count(*) AS count FROM runs WHERE campaign_id=? GROUP BY lane,status ORDER BY lane,status", (campaign["id"],))
        emit({"mode": "fixture", "not_live": True, "start": start.isoformat(), "campaign": campaign["id"], "totals": totals,
              "note": "No app was built, no video was rendered, and nothing was published."})
    return 0


def _terminate(_signum, _frame):
    raise KeyboardInterrupt


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["loops"]:
        from .loops import main as loop_main
        return loop_main(argv[1:])
    signal.signal(signal.SIGTERM, _terminate)
    try:
        args = arguments(argv)
        if args.cmd == "loops":
            raise StateError("Use python3 -m venture_loop loops [--root DIR] COMMAND; Studio options do not apply")
        return do(args)
    except Busy as exc:
        emit({"state": "busy", "message": str(exc)})
        return 0
    except (StateError, ConfigError, AdapterFailure) as exc:
        print(f"Venture Loop: {exc}", file=sys.stderr)
        return 2
    except (OSError, sqlite3.Error) as exc:
        print(f"Venture Loop: local file or journal error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
