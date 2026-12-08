"""Time admission and bounded execution; external work lives behind one adapter."""
from __future__ import annotations

import json
import re
from datetime import date, datetime, time, timedelta
from pathlib import Path

from .adapter import AdapterFailure
from .artifacts import EvidenceError, read_package, seal_package, sha_json
from .config import Workflow
from .evidence import (approval, check_feedback, lock_scope, need, outcome, release_receipt,
                       review_route, safe_hold, shortlisted, verified, video_id, video_receipt)
from .state import State, StateError

ACTIVE = {"queued", "running"}
MUTATORS = {"build", "frontend", "backend", "repair"}
AFTER_PASS = {"feedback_context", "learn", "finalize", "seal_package"}
MEDIA = {"capture", "music", "render", "preview"}
PRIVATE_PHASES = {"publish_release": "private_package_verified", "publish_site": "external_site_not_requested"}
APPROVAL_REASON = {"BUILD": "BUILD · admitted within the approved campaign subject",
                   "MODIFY": "APPROVAL_MODIFY · private review; no build",
                   "STOP": "APPROVAL_STOP · no build"}


def parse_date(value: str) -> date:
    try:
        result = date.fromisoformat(value)
    except (ValueError, TypeError) as exc:
        raise StateError("Date must be YYYY-MM-DD") from exc
    if not isinstance(value, str) or result.isoformat() != value or not 1970 <= result.year < 9999:
        raise StateError("Date must be YYYY-MM-DD with year 1970–9998")
    return result


def date_at(day: date, hhmm: str, workflow: Workflow) -> datetime:
    return datetime.combine(day, time.fromisoformat(hhmm), workflow.zone)


def day_window(lane: str, local_day: date, workflow: Workflow) -> datetime:
    if lane == "shortlist":
        return date_at(local_day, workflow.schedule["shortlist_cutoff"], workflow)
    return date_at(local_day + timedelta(days=1), "00:00", workflow)


def plan(workflow: Workflow, start: date) -> dict:
    days = []
    for index, theme in enumerate(workflow.themes):
        on = start + timedelta(days=index)
        when = lambda key: date_at(on, workflow.schedule[key], workflow).isoformat()
        days.append({"date": on.isoformat(), "day": index + 1, "theme": theme["label"], "focus": theme["focus"],
                     "brief_at": when("brief"), "creation_at": when("creation"),
                     "release_when": "same-day sealed package",
                     "video_not_before": when("video_not_before"),
                     "video_when": "same-day release and site readback",
                     "video_format": "premiere" if index == 6 else "build_log"})
    return {"schema": "venture-loop/plan-v1", "timezone": workflow.timezone, "workflow_hash": workflow.digest,
            "shortlist_at": date_at(start - timedelta(days=1), workflow.schedule["shortlist"], workflow).isoformat(),
            "shortlist_cutoff": date_at(start, workflow.schedule["shortlist_cutoff"], workflow).isoformat(), "days": days}


class Engine:
    def __init__(self, state: State, campaign: dict, workflow: Workflow, adapter, clock=None):
        self.state = state
        self.campaign = campaign
        self.workflow = workflow
        self.adapter = adapter
        self.mode = campaign["mode"]
        self.private = self.mode == "configured" and workflow.delivery == "private"
        self.clock = clock or (lambda: datetime.now(workflow.zone))
        self.outbox = state.root / "private-packages" if self.private else state.root / "outbox" / "releases"
        self.manual_rehearsal = False

    def now(self) -> datetime:
        return self.clock().astimezone(self.workflow.zone)

    def _package_campaign(self) -> dict:
        return {**self.campaign, "delivery": self.workflow.delivery}

    def _window(self, lane: str, on: date) -> datetime:
        return day_window("creation" if self.manual_rehearsal and lane == "shortlist" else lane, on, self.workflow)

    def rehearse_first_day(self) -> list[dict]:
        """Explicit same-date private acceptance, never a way to force a production run."""
        now = self.now()
        need(self.private and self.workflow.rehearsal_subject is not None and self.campaign["start"] == now.date().isoformat(),
             "REHEARSAL_NOT_AUTHORIZED", "A private, current, preselected rehearsal is required")
        need(not self.state.stopped() and not self.state.one("SELECT 1 FROM runs WHERE campaign_id=?", (self.campaign["id"],)),
             "REHEARSAL_NOT_FRESH", "Choose a fresh private journal; no retry or replay")
        self.manual_rehearsal = True
        rows = []
        try:
            for lane in ("shortlist", "brief", "creation", "release", "video"):
                if self.state.stopped() or self.now().date() != now.date():
                    break
                row = self.drive(lane, now.date(), 1)
                rows.append(row)
                if row["status"] not in {"succeeded", "awaiting_review"}:
                    break
        finally:
            self.manual_rehearsal = False
        return rows

    def tick(self) -> dict:
        now = self.now()
        if self.state.stopped():
            return {"state": "stopped", "campaign": self.campaign["id"]}
        if self.workflow.rehearsal_subject is not None:
            raise StateError("Manual acceptance journals cannot be scheduled or replayed")
        timestamp = now.isoformat()
        self.state.recover_interrupted(self.campaign, timestamp)
        for run in self.state.rows("SELECT * FROM runs WHERE campaign_id=? AND status IN ('queued','running')", (self.campaign["id"],)):
            if now >= day_window(run["lane"], parse_date(run["date"]), self.workflow):
                previous = " · " + run["reason"] if run["reason"] else " · no backfill"
                self.state.hold(run["id"], timestamp, "WINDOW_CLOSED" + previous)
        start = parse_date(self.campaign["start"])
        day = (now.date() - start).days + 1
        if day > 7:
            self.state.close_campaign(self.campaign["id"], timestamp)
            return {"state": "window_closed", "campaign": self.campaign["id"]}
        processed = []
        if date_at(start - timedelta(days=1), self.workflow.schedule["shortlist"], self.workflow) <= now < day_window("shortlist", start, self.workflow):
            processed.append(self.drive("shortlist", start, 1))
        if 1 <= day <= 7 and not self.state.stopped():
            on = now.date()
            schedule = self.workflow.schedule
            if now >= date_at(on, schedule["brief"], self.workflow):
                processed.append(self.drive("brief", on, day))
            if now >= date_at(on, schedule["creation"], self.workflow) and not self.state.stopped():
                creation = self.drive("creation", on, day)
                processed.append(creation)
                if creation["status"] == "succeeded" and not self.state.stopped():
                    processed.append(self.drive("release", on, day))
            if self.now().date() == on and self.now() >= date_at(on, schedule["video_not_before"], self.workflow) and not self.state.stopped():
                processed.append(self.drive("video", on, day))
        return {"state": "ticked", "campaign": self.campaign["id"], "date": now.date().isoformat(),
                "runs": [{k: r[k] for k in ("id", "lane", "day", "status", "current_node", "reason")} for r in processed]}

    def drive(self, lane: str, day: date, day_number: int) -> dict:
        now = self.now()
        run = self.state.enqueue(self.campaign["id"], day.isoformat(), day_number,
                                 self.workflow.themes[day_number - 1]["label"], lane,
                                 self.workflow.lanes[lane]["start"], now.isoformat())
        if run["status"] not in ACTIVE:
            return run
        if lane == "video":
            release = self.state.lane_run(run["campaign_id"], run["date"], "release")
            creation = self.state.lane_run(run["campaign_id"], run["date"], "creation")
            if (not release or release["status"] in ACTIVE) and (not creation or creation["status"] != "held"):
                # Usually the release finishes inside the same tick; keep missing upstream visible without backfill.
                if not release or not self.maybe(release, "publish_site"):
                    with self.state.transaction():
                        if run["reason"] != "WAITING_FOR_RELEASE_SITE":
                            self.state.db.execute("UPDATE runs SET reason=?,updated_at=? WHERE id=? AND status='queued'",
                                                  ("WAITING_FOR_RELEASE_SITE", now.isoformat(), run["id"]))
                    return self.state.run(run["id"])
        while run["status"] in ACTIVE and not self.state.stopped():
            if self.now() >= self._window(lane, day):
                self.state.hold(run["id"], self.now().isoformat(), "WINDOW_CLOSED · no backfill")
                break
            self.step(run)
            run = self.state.run(run["id"])
        return self.state.run(run["id"])

    def maybe(self, run: dict | None, action: str) -> dict | None:
        if not run:
            return None
        node = self.workflow.action(run["lane"], action)
        return self.state.output(run["id"], node["id"]) if node else None

    def required(self, run: dict | None, action: str, code="PREREQUISITE_MISSING") -> dict:
        item = self.maybe(run, action)
        need(item is not None, code, f"Missing successful {action.replace('_', ' ')} checkpoint")
        return item

    def output(self, run, action, code="PREREQUISITE_MISSING") -> dict:
        return self.required(run, action, code)["output"]

    def upstream(self, run: dict, lane: str, prior_day: bool = False) -> dict | None:
        day = parse_date(run["date"]) - timedelta(days=int(prior_day))
        return self.state.lane_run(run["campaign_id"], day.isoformat(), lane)

    def _lock_gate(self, run: dict) -> dict:
        need(self.output(run, "approval_gate")["decision"] == "BUILD", "NON_BUILD", "Do not act without typed BUILD authority")
        return self.output(run, "lock_scope")

    def _proof(self, run: dict) -> tuple[dict, Path]:
        v = self.required(run, "verify")
        action = self.workflow.action("creation", "verify")
        directory = self.state.attempt_dir(run["id"], action["id"], v["attempt"])
        need(v["output"]["generation"] == self._generation(run), "VERIFICATION_STALE", "Installer must be regenerated and tested after workspace changes")
        verified(v["output"], directory, self.mode, self.workflow.architectures, private=self.private,
                 minimum_macos=self.workflow.minimum_macos)
        return {**v["output"], "invocation_id": v["invocation_id"]}, directory

    def _generation(self, run: dict) -> str:
        # Each successful writer replaces generation evidence. Review can't inherit yesterday's or pre-repair tests.
        changed = [row["invocation_id"] for row in self.state.attempts(run["id"]) if row["status"] == "succeeded" and
                   self.workflow.node("creation", row["node"]).get("capability") == "build"]
        return ":".join(changed)

    def _verdict(self, run: dict) -> tuple[str, str]:
        scope = self._lock_gate(run)
        verification, _ = self._proof(run)
        review = self.output(run, "review")
        repairs = self.state.next_number(run["id"], self.workflow.action("creation", "repair")["id"]) - 1
        limit = self.workflow.action("creation", "repair").get("max_visits", 1)
        return review_route(review, verification, scope, verification["invocation_id"], repairs, limit)

    def _after_pass(self, run: dict) -> None:
        saved = self.output(run, "review_gate")
        current, _ = self._verdict(run)
        need(saved["verdict"] == "PASS" and current == "PASS" and
             saved["review_invocation"] == self.required(run, "review")["invocation_id"],
             "NO_CURRENT_PASS", "Need a current independent PASS on this exact package")

    def _release_receipt(self, action: str, receipt: dict, package: dict) -> None:
        release_receipt(receipt, package, self.mode, private_phase=PRIVATE_PHASES[action] if self.private else None)

    def _shortlist_subject(self, output: dict, on: str) -> dict:
        if self.private and self.workflow.rehearsal_subject is not None:
            need(output == {"target_date": on, "explicit_rehearsal_subject": self.workflow.rehearsal_subject},
                 "REHEARSAL_SCOPE_MISMATCH", "Private test must retain the explicit same-day test subject")
            return self.workflow.rehearsal_subject
        return shortlisted(output, on)

    def _release_context(self, run: dict, *, is_video: bool) -> tuple[dict, dict]:
        creation = self.upstream(run, "creation")
        need(creation is not None and creation["status"] == "succeeded", "NO_CURRENT_RELEASE", "No sealed exact-day Creation package")
        package = self.output(creation, "seal_package")
        manifest = read_package(self.outbox, package, run=creation, campaign=self._package_campaign(), mode=self.mode)
        if is_video:
            release = self.upstream(run, "release")
            for action in ("publish_release", "publish_site"):
                receipt = self.output(release, action, "NO_CURRENT_RELEASE")
                self._release_receipt(action, receipt, package)
        return package, manifest

    def _check_uncertain(self, run: dict) -> None:
        blocked_lane = "creation" if run["lane"] == "brief" else run["lane"]
        previous = self.state.one("SELECT id FROM runs WHERE campaign_id=? AND lane=? AND uncertain=1 LIMIT 1",
                                  (run["campaign_id"], blocked_lane))
        need(previous is None, "RECONCILIATION_REQUIRED", f"Resolve uncertain {blocked_lane} work before admitting another run in that lane")

    def _control(self, node: dict, run: dict):
        action = node["action"]
        if action == "prepare_brief":
            self._check_uncertain(run)
            campaign = self.campaign
            if run["day"] == 1:
                shortlist = self.output(self.upstream(run, "shortlist"), "generate_shortlist", "NO_VETTED_SHORTLIST")
                subject = self._shortlist_subject(shortlist, run["date"])
                subject = {key: subject[key] for key in ("slug", "name", "idea")}
                last_status = None
            else:
                need(bool(campaign["slug"]), "CAMPAIGN_NOT_LOCKED", "Day 1 did not lock an approved product")
                prior = self.upstream(run, "creation", prior_day=True)
                need(prior is not None and prior["status"] not in ACTIVE, "PREVIOUS_DAY_UNRESOLVED", "Previous calendar day did not finish; no silent backfill")
                need(not prior["uncertain"], "RECONCILIATION_REQUIRED", "Previous day has an uncertain effect")
                subject = {"slug": campaign["slug"], "name": campaign["name"], "idea": campaign["thesis"]}
                last_status = prior["status"]
            focus = self.workflow.themes[run["day"] - 1]["focus"]
            if last_status == "held":
                focus = "Fix the previous day's blocking defect before today's theme. " + focus
            return {"subject": subject, "focus": focus, "previous_creation": last_status}, None, "Prepared exact-day brief", None
        if action == "approval_gate":
            brief = self.output(self.upstream(run, "brief"), "prepare_brief")
            result = self.output(run, "approve")
            approval(result, brief)
            verdict = result["decision"]
            return {"decision": verdict}, verdict, APPROVAL_REASON[verdict], None
        if action == "lock_scope":
            need(self.output(run, "approval_gate")["decision"] == "BUILD", "NON_BUILD", "Scope requires BUILD")
            brief = self.output(self.upstream(run, "brief"), "prepare_brief")
            scope = lock_scope(self.output(run, "approve"), brief, run)
            subject = None
            if run["day"] == 1 and not self.campaign["slug"]:
                subject = (run["campaign_id"], scope["slug"], brief["subject"]["name"], scope["selected_idea"])
            return scope, None, "Scope fixed for this run", subject
        if action == "review_gate":
            branch, summary = self._verdict(run)
            return {"verdict": branch, "review_invocation": self.required(run, "review")["invocation_id"]}, branch, summary, None
        if action == "feedback_context":
            self._after_pass(run)
            previous = self.maybe(self.upstream(run, "release", prior_day=True), "collect_feedback")
            return {"available": bool(previous), "report": previous["output"] if previous else None}, None, (
                "Read previous-day feedback" if previous else "Feedback unavailable; Creation continues"), None
        if action == "seal_package":
            self._after_pass(run)
            scope = self._lock_gate(run)
            proof, directory = self._proof(run)
            final = self.output(run, "finalize")
            outcome(final, run["day"])
            need(not self.state.stopped(), "STOP_REQUESTED", "Stop set before package sealing")
            package = seal_package(self.outbox, run=run, campaign=self._package_campaign(), scope=scope, verification=proof,
                                   verification_dir=directory, review=self.output(run, "review"), final=final,
                                   mode=self.mode, now=self.now().isoformat())
            return package, None, "Sealed a fixture only" if self.mode == "fixture" else "Sealed same-run reviewed installer", None
        if action in {"release_gate", "video_gate"}:
            package, _ = self._release_context(run, is_video=action == "video_gate")
            return package, None, "Rechecked immutable same-day package", None
        raise StateError("Unknown control action")

    def _attempt_file_context(self, run: dict, action: str) -> tuple[dict, Path]:
        data = self.required(run, action)
        directory = self.state.attempt_dir(run["id"], self.workflow.action(run["lane"], action)["id"], data["attempt"])
        return data["output"], directory

    def _context(self, node: dict, run: dict) -> dict:
        action, lane = node["action"], run["lane"]
        self._check_uncertain(run)
        deadline = self._window(lane, parse_date(run["date"]))
        if lane == "shortlist":
            deadline = min(deadline, self.now() + timedelta(hours=8))
        ctx = {"deadline": deadline.isoformat(), "delivery": self.workflow.delivery,
               "target_architectures": list(self.workflow.architectures)}
        if self.mode == "configured" and self.workflow.minimum_macos is not None:
            ctx["minimum_macos"] = self.workflow.minimum_macos
        if lane == "creation":
            ctx["brief"] = self.output(self.upstream(run, "brief"), "prepare_brief", "NO_DAILY_BRIEF")
            if action in {"research", "market_research", "customer_validation"}:
                need(self.output(run, "approval_gate")["decision"] == "BUILD", "NON_BUILD", "No research for a non-BUILD decision")
            elif action != "approve":
                ctx["scope"] = self._lock_gate(run)
            if action == "repair":
                need(self.output(run, "review_gate")["verdict"] == "REWORK" and self._verdict_for_repair(run),
                     "REPAIR_NOT_AUTHORIZED", "Repair requires the current REWORK branch")
            if action == "verify":
                self.required(run, "build")
            if action in {"review", "repair"}:
                proof, proof_dir = self._proof(run)
                ctx.update(verification=proof, verification_dir=str(proof_dir))
            if action in AFTER_PASS:
                self._after_pass(run)
        if lane in {"release", "video"}:
            gate = "release_gate" if lane == "release" else "video_gate"
            checked = self.output(run, gate)
            package, manifest = self._release_context(run, is_video=lane == "video")
            need(checked == package, "PACKAGE_GATE_MISMATCH", "Package changed since the lane gate")
            installer = next(f for f in manifest["files"] if f["role"] == "installer")
            ctx.update(package=package, package_dir=str(self.outbox / package["id"]),
                       installer_sha256=installer["sha256"],
                       brief={"subject": {"slug": self.campaign["slug"], "name": self.campaign["name"]}})
            if action in {"publish_site", "collect_feedback"}:
                self._release_receipt("publish_release", self.output(run, "publish_release"), package)
            if action == "collect_feedback":
                self._release_receipt("publish_site", self.output(run, "publish_site"), package)
            if lane == "video":
                ctx.update(video_job_id=video_id(package, run["day"]),
                           video_format="premiere" if manifest["campaign"]["final"] else "build_log")
                if action in {"music", "render", "preview"}:
                    capture, cap_dir = self._attempt_file_context(run, "capture")
                    video_receipt("capture", capture, package=package, run=run, mode=self.mode, directory=cap_dir,
                                  installer_sha256=ctx["installer_sha256"])
                    ctx.update(capture=capture, capture_dir=str(cap_dir))
                if action in {"render", "preview"}:
                    music, music_dir = self._attempt_file_context(run, "music")
                    video_receipt("music", music, package=package, run=run, mode=self.mode, directory=music_dir)
                    ctx.update(music=music, music_dir=str(music_dir))
                if action == "preview":
                    render, render_dir = self._attempt_file_context(run, "render")
                    video_receipt("render", render, package=package, run=run, mode=self.mode, directory=render_dir,
                                  capture=ctx["capture"], music=ctx["music"])
                    ctx.update(render=render, render_dir=str(render_dir))
        return ctx

    def _verdict_for_repair(self, run: dict) -> bool:
        # The repair's own intent is already journaled; only earlier repair intents count against this branch.
        proof, _ = self._proof(run)
        review = self.required(run, "review")
        gate = self.output(run, "review_gate")
        prior_repairs = self.state.next_number(run["id"], self.workflow.action("creation", "repair")["id"]) - 2
        branch, _ = review_route(review["output"], proof, self._lock_gate(run), proof["invocation_id"], prior_repairs,
                                 self.workflow.action("creation", "repair").get("max_visits", 1))
        return branch == "REWORK" and gate["review_invocation"] == review["invocation_id"]

    def _private_task(self, request: dict, directory: Path) -> dict | None:
        if not self.private:
            return None
        action, ctx = request["action"], request["context"]
        if action == "generate_shortlist" and self.workflow.rehearsal_subject is not None:
            return {"target_date": request["date"], "explicit_rehearsal_subject": self.workflow.rehearsal_subject}
        if action in PRIVATE_PHASES:
            payload = {"package_id": ctx["package"]["id"], "manifest_sha256": ctx["package"]["manifest_sha256"],
                       "private_rehearsal": True, "phase": PRIVATE_PHASES[action], "public_effect": False}
            return {**payload, "readback_receipt": sha_json({**payload, "invocation_id": request["invocation_id"]})}
        if action == "collect_feedback":
            return {"slug": self.campaign["slug"], "totals": {}, "unavailable": ["No publishing in private rehearsal"]}
        if action == "preview":
            payload = {"schema": "venture-loop/private-preview-v1", "job_id": ctx["video_job_id"],
                       "package": ctx["package"], "format": ctx["video_format"], "submitted": False,
                       "video": ctx["render"]["video"], "cover": ctx["render"]["cover"], "render_dir": ctx["render_dir"]}
            with (directory / "private-preview.json").open("x", encoding="utf-8") as stream:
                json.dump(payload, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
            return {"private_preview": True, "preview_receipt": sha_json(payload), "submitted": False}
        need(request["capability"] not in {"release", "preview"}, "PRIVATE_NO_PUBLIC_WORKER", "External publishing/preview actions are disabled")
        return None

    def _validate_result(self, action: str, output: dict, run: dict, ctx: dict, directory: Path) -> str:
        fixture_tag = " (fixture)" if self.mode == "fixture" else ""
        if action == "generate_shortlist":
            self._shortlist_subject(output, run["date"])
            if self.private and self.workflow.rehearsal_subject is not None:
                return "Admitted preselected private test app; no market validation"
            return "Admitted exact-date S1 with two qualifying critiques" + fixture_tag
        if action == "approve":
            approval(output, ctx["brief"])
            return "Recorded typed approval"
        if action == "verify":
            verified(output, directory, self.mode, self.workflow.architectures, private=self.private,
                     minimum_macos=self.workflow.minimum_macos)
            output["generation"] = self._generation(run)
            return ("Verified exact installer" if output["accepted"] else "Tests did not pass; review required") + fixture_tag
        if action == "review":
            return "Recorded independent review for deterministic routing" + fixture_tag
        if action == "finalize":
            outcome(output, run["day"])
            return "Recorded daily outcome and notes" + fixture_tag
        if action in PRIVATE_PHASES:
            self._release_receipt(action, output, ctx["package"])
            if self.private:
                return "Verified private package; no public release" if action == "publish_release" else "No public site requested"
            return ("Simulated release/site readback; no publication" if self.mode == "fixture" else "Confirmed same-package readback")
        if action == "collect_feedback":
            check_feedback(output, self.campaign)
            return "Recorded available counts; missing is not zero"
        if action == "preview" and self.private:
            need(output.get("private_preview") is True and output.get("submitted") is False,
                 "PREVIEW_UNVERIFIED", "Private preview only; no connector access")
            return "Local preview files verified; no connector or upload"
        if action in MEDIA:
            video_receipt(action, output, package=ctx["package"], run=run, mode=self.mode, directory=directory,
                          capture=ctx.get("capture"), music=ctx.get("music"), render=ctx.get("render"),
                          installer_sha256=ctx["installer_sha256"])
            if self.mode == "fixture":
                return "Simulated media checkpoint; no capture, encode or upload"
            return {"capture": "Verified current app-window motion", "music": "Verified cleared instrumental evidence",
                    "render": "Verified private video and cover", "preview": "Exact preview ready; not uploaded"}[action]
        return "Worker checkpoint completed" + fixture_tag

    def _terminal(self, run: dict, node: dict, dest: str, output: dict, branch: str | None) -> None:
        lane, action = run["lane"], node["action"]
        if branch in {"STOP", "MODIFY", "HOLD"}:
            need(dest == "@held", "UNSAFE_GRAPH_ROUTE", "Stop / Modify / Hold may only end the lane in hold")
        if dest == "@held" or not dest.startswith("@"):
            return
        expected = {"shortlist": "generate_shortlist", "brief": "prepare_brief", "creation": "seal_package",
                    "release": "publish_site", "video": "preview"}[lane]
        need(action == expected or self.maybe(run, expected) is not None, "UNSAFE_GRAPH_ROUTE", "Cannot finish without the lane's final proof checkpoint")
        if lane == "creation" and action != "seal_package":
            self._after_pass(run)
            creation_package = self.output(run, "seal_package")
            read_package(self.outbox, creation_package, run=run, campaign=self._package_campaign(), mode=self.mode)

    def step(self, run: dict) -> None:
        node = self.workflow.node(run["lane"], run["current_node"])
        node_id, action = node["id"], node["action"]
        number = self.state.next_number(run["id"], node_id)
        timestamp = self.now().isoformat()
        if number > node.get("max_visits", 1):
            self.state.hold(run["id"], timestamp, "VISIT_LIMIT · no additional dispatch")
            return
        if self.state.stopped():
            return
        invoked = False
        costly_or_write = action == "seal_package" or node.get("capability") in {"build", "release", "media", "preview", "verify"}
        try:
            invocation = self.state.admit(run["id"], node_id, number, timestamp)
            branch, subject = None, None
            if node["kind"] == "control":
                invoked = action == "seal_package"
                output, branch, summary, subject = self._control(node, run)
            else:
                ctx = self._context(node, run)
                directory = self.state.attempt_dir(run["id"], node_id, number)
                directory.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                directory.mkdir(mode=0o700)
                product_dir = self.state.root / "products" / run["campaign_id"]
                product_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
                if product_dir.is_symlink() or directory.resolve() != directory.absolute():
                    raise EvidenceError("WORKSPACE_PATH_INVALID", "Private work locations must not resolve through symlinks")
                prior = {key: data["output"] for key in node.get("uses", []) if (data := self.state.output(run["id"], key)) is not None}
                request = {"schema": "venture-loop/request-v1", "invocation_id": invocation, "run_id": run["id"],
                           "campaign_id": run["campaign_id"], "date": run["date"], "day": run["day"], "theme": run["theme"],
                           "lane": run["lane"], "node": node_id, "attempt": number, "action": action, "mode": self.mode,
                           "instruction": node["instruction"], "capability": node["capability"], "context": ctx,
                           "prior": prior, "work_dir": str(directory), "product_dir": str(product_dir)}
                need(not self.state.stopped(), "STOP_REQUESTED", "No work dispatched after STOP")
                output = self._private_task(request, directory)
                if output is None:
                    invoked = True
                    result = self.adapter.execute(action, request, directory, self.state.stop)
                    if self.state.stopped():
                        raise EvidenceError("STOP_REQUESTED", "Worker returned after STOP; reconcile before further effects")
                    if self.now() >= datetime.fromisoformat(ctx["deadline"]):
                        raise EvidenceError("WINDOW_CLOSED", "Late reply rejected; no backfill")
                    if result["status"] == "hold":
                        self.state.hold(run["id"], self.now().isoformat(), safe_hold(result.get("reason")))
                        return
                    output = result["output"]
                summary = self._validate_result(action, output, run, ctx, directory)
            dest = node["routes"][branch] if branch else node["next"]
            self._terminal(run, node, dest, output, branch)
            need(not self.state.stopped(), "STOP_REQUESTED", "Stop set before checkpoint commit")
            need(self.now() < self._window(run["lane"], parse_date(run["date"])),
                 "WINDOW_CLOSED", "Checkpoint finished after its window; no backfill")
            preview_reason = ("FIXTURE_PREVIEW · no video or upload" if self.mode == "fixture" else
                              "PRIVATE_PREVIEW · local only; no connector or upload" if self.private else
                              "AWAITING_EXACT_REVIEW · no upload")
            reason = summary if dest == "@held" else preview_reason if dest == "@awaiting_review" else None
            self.state.complete(run["id"], node_id, number, self.now().isoformat(), dest, output, summary,
                                reason=reason, subject=subject)
            if subject:
                self.campaign = self.state.active()
        except AdapterFailure as exc:
            message = f"{safe_hold(exc.code)} · {exc.message}"
            self.state.hold(run["id"], self.now().isoformat(), message, self.mode == "configured" and exc.uncertain)
            if exc.code == "INTERRUPTED":
                raise KeyboardInterrupt from None
        except EvidenceError as exc:
            message = ("Exact file ref could not be verified; inspect the private attempt" if exc.code.startswith("ARTIFACT_")
                       else exc.message)
            self.state.hold(run["id"], self.now().isoformat(), f"{exc.code} · {message}",
                            self.mode == "configured" and invoked and costly_or_write)
        except KeyboardInterrupt:
            self.state.hold(run["id"], self.now().isoformat(), "INTERRUPTED_ATTEMPT · no automatic replay", self.mode == "configured" and invoked)
            raise
        except (OSError, StateError):
            self.state.hold(run["id"], self.now().isoformat(), "LOCAL_STATE_ERROR · inspect journal and workspace", self.mode == "configured" and invoked)
        except Exception:
            self.state.hold(run["id"], self.now().isoformat(), "INTERNAL_ERROR · no automatic replay", self.mode == "configured" and invoked)
            raise
