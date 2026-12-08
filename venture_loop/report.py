"""Redacted, read-only CLI and dashboard projections."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from .config import Workflow
from .state import State, StateError

RUN_FIELDS = ("id", "campaign_id", "date", "day", "theme", "lane", "status", "current_node", "reason",
              "started_at", "updated_at", "ended_at")


def pinned(campaign: dict, fallback: Workflow | None = None) -> Workflow:
    if fallback is not None and fallback.digest == campaign["workflow_hash"]:
        return fallback
    result = Workflow.parse(campaign["workflow_source"])
    if result.digest != campaign["workflow_hash"]:
        raise StateError("Pinned campaign graph hash does not match its source")
    return result


def project_run(run: dict) -> dict:
    return {**{field: run[field] for field in RUN_FIELDS}, "uncertain": bool(run["uncertain"])}


def status(root: Path, config: Workflow) -> dict:
    with State(root) as state, state.transaction(write=False):
        last = state.one("SELECT * FROM campaigns ORDER BY (ended_at IS NULL) DESC,rowid DESC LIMIT 1")
        current = pinned(last, config) if last else config
        campaigns = state.rows("SELECT id,start,days,slug,name,mode,ended_at FROM campaigns ORDER BY rowid DESC LIMIT 12")
        runs = [project_run(run) for run in state.rows("SELECT * FROM runs ORDER BY date DESC,updated_at DESC,rowid DESC LIMIT 160")]
        return {"schema": "venture-loop/status-v1", "studio": current.studio, "mode": last["mode"] if last else None,
                "timezone": current.timezone, "as_of": datetime.now(current.zone).isoformat(timespec="seconds"),
                "delivery": current.delivery, "architectures": list(current.architectures),
                "stop": state.stopped(), "workflow_hash": current.digest, "source_differs": config.digest != current.digest,
                "schedule": current.schedule, "campaigns": campaigns, "runs": runs, "graph": current.projection()}


def detail(root: Path, config: Workflow, run_id: str) -> dict | None:
    with State(root) as state, state.transaction(write=False):
        run = state.run(run_id)
        if not run:
            return None
        campaign = state.one("SELECT * FROM campaigns WHERE id=?", (run["campaign_id"],))
        graph = pinned(campaign, config)
        attempts = [{key: a[key] for key in ("node", "attempt", "status", "started_at", "ended_at", "reason", "summary")}
                    for a in state.attempts(run_id)]
        events = state.rows("SELECT at,node,type,message FROM events WHERE run_id=? ORDER BY seq", (run_id,))
        reply = {"run": project_run(run), "delivery": graph.delivery,
                 "lane": graph.lane_projection(run["lane"]), "attempts": attempts, "events": events}
        if run["lane"] in {"creation", "release", "video"}:
            creation = state.lane_run(run["campaign_id"], run["date"], "creation")
            source = graph.action("creation", "seal_package")
            if creation and creation["status"] == "succeeded":
                package = state.output(creation["id"], source["id"])
                if package:
                    reply["package"] = {key: package["output"][key] for key in ("id", "manifest_sha256")}
        return reply
