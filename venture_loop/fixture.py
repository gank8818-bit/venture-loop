"""Deterministic rehearsal only. All effect receipts are explicitly synthetic."""
from __future__ import annotations

from .artifacts import make_ref, sha_json
from .evidence import FLOORS


class FixtureAdapter:
    def execute(self, action: str, request: dict, attempt_dir, stop_path) -> dict:
        ctx = request["context"]
        day = request["day"]
        invitation = request["invocation_id"]
        package = ctx.get("package", {})
        media = {"package_id": package.get("id"), "manifest_sha256": package.get("manifest_sha256"),
                 "job_id": ctx.get("video_job_id"), "fixture": True}
        output = {"summary": f"Simulated {action.replace('_', ' ')} · Day {day}"}
        hold = None
        if action == "generate_shortlist":
            output.update(target_date=request["date"], candidates=[{
                "slug": "field-cards", "name": "Field Cards", "idea": "Turn field observations into searchable local cards",
                "critics": [{"receipt": sha_json([invitation, index]), "admitted": True, "known_equivalent": False,
                             "native_mac_fit": True, "scores": FLOORS} for index in (1, 2)],
            }])
        elif action == "approve":
            subject = ctx["brief"]["subject"]
            output.update(decision="BUILD", venture_slug=subject["slug"], selected_idea=subject["idea"],
                          objective=ctx["brief"]["focus"], permissions="Local workspace only",
                          success_criteria="Create, find and reopen a local field card")
        elif action == "verify":
            candidate = attempt_dir / "fixture-installer.txt"
            candidate.write_text(f"FIXTURE — not an app or a DMG. Day {day}, pass {request['attempt']}.\n", encoding="utf-8")
            output.update(accepted=True, installer=make_ref(attempt_dir, candidate))
        elif action == "review":
            proof = ctx["verification"]
            needs_repair = day == 2 and request["attempt"] == 1
            output.update(verdict="REWORK" if needs_repair else "PASS", scope_id=ctx["scope"]["id"],
                          verification_id=proof["invocation_id"], installer_sha256=proof["installer"]["sha256"],
                          review_receipt=sha_json([invitation, "synthetic independent review"]))
        elif action == "finalize":
            output["changelog"] = f"## Day {day} of 7\n\nFixture only: exercised {request['theme'].lower()}.\n"
            if day == 7:
                output.update(review="Fixture review. No product was built.", lessons="Preserve one review gate and an independent video state.")
        elif action in {"publish_release", "publish_site"}:
            output.update(package_id=package["id"], manifest_sha256=package["manifest_sha256"], fixture=True)
        elif action == "collect_feedback":
            output.update(slug=ctx["brief"]["subject"]["slug"], totals={"views": None}, unavailable=["All fixture platforms"])
        elif action in {"capture", "music", "render", "preview"}:
            output.update(media)
            if action == "capture" and day == 3:
                hold = "APP_WINDOW_RECORDER_UNAVAILABLE"
        elif action not in {"research", "market_research", "customer_validation", "plan", "build", "frontend", "backend", "repair", "learn"}:
            hold = "NO_FIXTURE_FOR_ACTION"
        return {"schema": "venture-loop/result-v1", "invocation_id": invitation,
                "status": "hold" if hold else "ok", "output": output, **({"reason": hold} if hold else {})}
