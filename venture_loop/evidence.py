"""Checks at the execution boundary. Worker prose is not release authority."""
from __future__ import annotations

import math
import re
from pathlib import Path
from urllib.parse import urlsplit

from .artifacts import EvidenceError, file_ref, sha_json
from .config import normalize_macos_version

SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")
HEX = re.compile(r"[0-9a-f]{64}\Z")
REASON = re.compile(r"[A-Z][A-Z0-9_]{2,63}\Z")
FLOORS = {"novelty": 4, "ambition": 4, "buildability": 3, "audience_specificity": 4, "organic_reach": 3, "mac_fit": 3}


def need(ok, code: str, message: str) -> None:
    if not ok:
        raise EvidenceError(code, message)


def text(value, limit=5_000) -> bool:
    return isinstance(value, str) and bool(value.strip()) and len(value) <= limit


def slug(value) -> bool:
    return isinstance(value, str) and 2 <= len(value) <= 60 and bool(SLUG.fullmatch(value))


def digest(value) -> bool:
    return isinstance(value, str) and bool(HEX.fullmatch(value))


def safe_hold(reason) -> str:
    # Only machine codes flow out of untrusted worker stdout into the dashboard.
    return reason if isinstance(reason, str) and REASON.fullmatch(reason) else "WORKER_HOLD"


def https(value) -> bool:
    if not text(value, 2_048) or any(c.isspace() for c in value):
        return False
    try:
        parts = urlsplit(value)
        return parts.scheme == "https" and bool(parts.hostname) and parts.username is None and parts.password is None
    except ValueError:
        return False


def shortlisted(data: dict, date: str) -> dict:
    candidates = data.get("candidates")
    need(data.get("target_date") == date and isinstance(candidates, list) and 1 <= len(candidates) <= 20,
         "SHORTLIST_UNQUALIFIED", "No qualified exact-date shortlist; private review only")
    seen = set()
    for candidate in candidates:
        need(isinstance(candidate, dict) and slug(candidate.get("slug")) and candidate["slug"] not in seen and
             text(candidate.get("name"), 140) and text(candidate.get("idea")), "SHORTLIST_UNQUALIFIED", "Malformed or duplicate candidate")
        seen.add(candidate["slug"])
        critics = candidate.get("critics")
        need(isinstance(critics, list) and len(critics) == 2, "SHORTLIST_UNQUALIFIED", "Two independent critic receipts required")
        refs = set()
        for critic in critics:
            need(isinstance(critic, dict) and digest(critic.get("receipt")) and critic["receipt"] not in refs and
                 critic.get("admitted") is True and critic.get("known_equivalent") is False and
                 critic.get("native_mac_fit") is True and isinstance(critic.get("scores"), dict),
                 "SHORTLIST_UNQUALIFIED", "A critic did not independently admit this idea")
            scores = critic["scores"]
            need(all(type(scores.get(axis)) is int and floor <= scores[axis] <= 5 for axis, floor in FLOORS.items()),
                 "SHORTLIST_UNQUALIFIED", "A critic score is below an admission floor")
            refs.add(critic["receipt"])
    return candidates[0]


def approval(data: dict, brief: dict) -> None:
    need(data.get("decision") in ("BUILD", "MODIFY", "STOP"), "APPROVAL_INVALID", "Expected one typed approval decision")
    if data["decision"] != "BUILD":
        return
    expected = brief["subject"]
    need(data.get("venture_slug") == expected["slug"] and data.get("selected_idea") == expected["idea"],
         "APPROVAL_SCOPE_MISMATCH", "BUILD must keep the vetted S1 / campaign subject")
    need(all(text(data.get(key)) for key in ("objective", "permissions", "success_criteria")),
         "APPROVAL_INVALID", "Missing objective, permissions, or acceptance checks")


def lock_scope(data: dict, brief: dict, run: dict) -> dict:
    approval(data, brief)
    need(data["decision"] == "BUILD", "NON_BUILD", "A non-BUILD decision cannot lock scope")
    scope = {"run_id": run["id"], "date": run["date"], "slug": data["venture_slug"],
             "selected_idea": data["selected_idea"], "objective": data["objective"],
             "permissions": data["permissions"], "acceptance": data["success_criteria"]}
    return {"id": sha_json(scope), **scope}


def verified(data: dict, directory: Path, mode: str,
             architectures: tuple[str, ...] = ("arm64", "x86_64"), *, private: bool = False,
             minimum_macos: str | None = None) -> None:
    need(type(data.get("accepted")) is bool and text(data.get("summary")), "VERIFICATION_INVALID", "Missing typed verification result")
    if data["accepted"] is False:
        return  # A reviewer can route a real test failure to repair; it cannot turn it into PASS.
    ext = (".txt",) if mode == "fixture" else (".dmg", ".zip") if private else (".dmg",)
    file_ref(directory, data.get("installer"), extensions=ext)
    if mode == "configured":
        targets = data.get("runtime_targets")
        check_names = ("tests_receipt", "signing_receipt", "resources_receipt")
        scope = "Intel/Apple Silicon" if architectures == ("arm64", "x86_64") else "/".join(architectures)
        exact_sha = data["installer"]["sha256"]
        # Preserve the historical receipt shape only for unversioned workflows.
        require_exact_sha = not private or minimum_macos is not None
        need(all(digest(data.get(key)) for key in check_names) and data.get("strict_signature") is True and
             isinstance(targets, list) and len(targets) == len(architectures) and all(isinstance(item, dict) for item in targets) and
             sorted(str(t.get("arch")) for t in targets) == sorted(architectures) and
             all((minimum_macos is not None or re.fullmatch(r"\d{1,2}\.\d{1,2}(?:\.\d{1,2})?", str(t.get("minimum_macos")))) and
                 t.get("launched") is True and digest(t.get("receipt")) and
                 (private or t.get("runtime_kind") == "installed_gui") and
                 (not require_exact_sha or t.get("installer_sha256") == exact_sha)
                 for t in targets) and len({t["receipt"] for t in targets}) == len(architectures) and
             (private or (data.get("signing_kind") == "developer_id" and digest(data.get("notarization_receipt")))),
             "VERIFICATION_EVIDENCE_MISSING", f"Exact installer needs test, signature, resources and {scope} runtime evidence")
        if minimum_macos is not None:
            expected = normalize_macos_version(minimum_macos)
            need(expected is not None and all(normalize_macos_version(t.get("minimum_macos")) == expected for t in targets),
                 "MINIMUM_MACOS_MISMATCH", f"Every runtime target must declare the pinned macOS {expected} deployment target")


def review_route(review: dict, verification: dict, scope: dict, verify_id: str, repairs: int, limit: int) -> tuple[str, str]:
    verdict = review.get("verdict")
    if verdict not in ("PASS", "REWORK", "STOP") or not text(review.get("summary")) or not digest(review.get("review_receipt")) or review.get("review_receipt") == verify_id:
        return "HOLD", "REVIEW_INVALID · need one typed independent verdict"
    if verdict == "STOP":
        return "HOLD", "REVIEW_STOP · no package sealed"
    matched = (review.get("scope_id") == scope["id"] and review.get("verification_id") == verify_id)
    if verdict == "PASS" and matched and verification["accepted"] is True and review.get("installer_sha256") == verification["installer"]["sha256"]:
        return "PASS", "PASS · verified scope and exact installer"
    if verdict == "REWORK" and not matched:
        return "HOLD", "REVIEW_INVALID · repair must use the current scope and verification"
    if repairs >= limit:
        return "HOLD", "REPAIR_LIMIT · no package sealed"
    if verdict == "PASS":
        return "REWORK", "PASS_EVIDENCE_MISMATCH · repair and verify again"
    return "REWORK", "REWORK · run a bounded repair and reverify"


def outcome(data: dict, day: int) -> None:
    need(text(data.get("summary"), 2_000) and text(data.get("changelog"), 24_000) and
         f"## Day {day} of 7" in data["changelog"].splitlines(), "OUTCOME_INCOMPLETE", "Missing the daily outcome or exact Day N of 7 heading")
    if day == 7:
        need(text(data.get("review"), 16_000) and text(data.get("lessons"), 16_000),
             "OUTCOME_INCOMPLETE", "Day 7 also requires product review and lessons")
    if "promo_brief" in data:
        need(text(data["promo_brief"], 8_000), "OUTCOME_INCOMPLETE", "Invalid promo brief")


def same_package(output: dict, package: dict) -> bool:
    return output.get("package_id") == package["id"] and output.get("manifest_sha256") == package["manifest_sha256"]


def release_receipt(data: dict, package: dict, mode: str, *, private_phase: str | None = None) -> None:
    if mode == "fixture":
        ok = data.get("fixture") is True and data.get("url") is None
    elif private_phase:
        ok = (data.get("private_rehearsal") is True and data.get("public_effect") is False and
              data.get("phase") == private_phase and data.get("url") is None and digest(data.get("readback_receipt")))
    else:
        ok = (data.get("fixture") is not True and data.get("private_rehearsal") is not True and
              https(data.get("url")) and digest(data.get("readback_receipt")))
    need(same_package(data, package) and ok, "RECEIPT_UNVERIFIED", "Require same-package confirmed readback, not a dispatch acknowledgment")


def check_feedback(data: dict, campaign: dict) -> None:
    totals, unavailable = data.get("totals"), data.get("unavailable")
    need(data.get("slug") == campaign["slug"] and isinstance(totals, dict) and len(totals) <= 24 and
         all(text(key, 80) and (value is None or type(value) is int and value >= 0) for key, value in totals.items()) and
         isinstance(unavailable, list) and len(unavailable) <= 24 and all(text(item, 120) for item in unavailable),
         "FEEDBACK_UNVERIFIED", "Feedback must preserve missing counts and match the campaign slug")


def video_receipt(action: str, data: dict, *, package: dict, run: dict, mode: str, directory: Path,
                  capture: dict | None = None, music: dict | None = None, render: dict | None = None,
                  installer_sha256: str | None = None) -> None:
    need(same_package(data, package) and data.get("job_id") == video_id(package, run["day"]),
         "MEDIA_WRONG_JOB", "Media receipt must match the exact same-day package and job")
    if mode == "fixture":
        need(data.get("fixture") is True and not any(k in data for k in ("url", "video", "cover", "clip", "audio")),
             "FIXTURE_EFFECT", "A fixture may simulate statuses only; no video or connector claim")
        return
    need(data.get("fixture") is not True, "MEDIA_FIXTURE", "Fixture evidence cannot be used in configured mode")
    if action == "capture":
        need(digest(installer_sha256) and data.get("installer_sha256") == installer_sha256,
             "CURRENT_BUILD_MISMATCH", "Capture receipt must name the exact packaged build")
        file_ref(directory, data.get("clip"), extensions=(".mov", ".mp4"))
        need(data.get("muted") is True and data.get("window_only") is True and type(data.get("playback_rate")) in {float, int} and
             data["playback_rate"] == 1 and data.get("motion_verified") is True and data.get("capture_date") == run["date"] and
             digest(data.get("recording_receipt")) and digest(data.get("motion_review_receipt")) and
             data["recording_receipt"] != data["motion_review_receipt"],
             "MOTION_EVIDENCE_MISSING", "Need exact current-build, muted, window-only motion and independent action/result review")
    elif action == "music":
        file_ref(directory, data.get("audio"), extensions=(".wav", ".flac", ".aif", ".aiff", ".m4a", ".mp3", ".ogg"))
        need(data.get("whole_source_voice_free") is True and data.get("public_use_cleared") is True and
             text(data.get("credit"), 400) and https(data.get("license_url")) and digest(data.get("beats_receipt")) and
             digest(data.get("source_review_receipt")), "MUSIC_EVIDENCE_MISSING", "Need exact-source, cleared voice-free music with beats and credit")
    elif action == "render":
        file_ref(directory, data.get("video"), extensions=(".mp4",))
        file_ref(directory, data.get("cover"), extensions=(".png", ".jpg", ".jpeg", ".webp"))
        duration = data.get("duration_s")
        need(capture is not None and music is not None and data.get("clip_sha256") == capture["clip"]["sha256"] and
             data.get("audio_sha256") == music["audio"]["sha256"] and type(duration) in {int, float} and
             30 <= duration <= 50 and math.isfinite(duration) and data.get("voice_free") is True and
             data.get("format") == ("premiere" if run["day"] == 7 else "build_log") and
             (run["day"] != 7 or data.get("stills_used_as_hero_or_cover") is False) and digest(data.get("qa_receipt")),
             "VIDEO_QA_MISSING", "Exact 30–50 second, voice-free film must pass independent QA against its source and expected format")
    elif action == "preview":
        need(render is not None and data.get("video_sha256") == render["video"]["sha256"] and
             data.get("cover_sha256") == render["cover"]["sha256"] and data.get("platform") == "youtube" and
             data.get("visibility") in ("private", "unlisted", "public") and text(data.get("channel"), 140) and
             digest(data.get("copy_sha256")) and digest(data.get("preview_receipt")) and data.get("submitted") is False and
             not (set(data) & {"post_id", "posted_url", "upload_id"}),
             "PREVIEW_UNVERIFIED", "Need an exact same-byte YouTube preview; never accept upload or post as a preview")


def video_id(package: dict, day: int) -> str:
    return "vlv-" + sha_json({**package, "day": day})[:24]
