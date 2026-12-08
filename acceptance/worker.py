"""Trusted local workers for the explicitly private Field Cards acceptance day."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]  # Fixed local imports under Python -I.
from artifact_check import CheckFailed, artifact_probe, digest
SUBJECT_SLUG = "field-cards-acceptance"
LOCAL_NOTES = {
    "research": "Use a native AppKit window and a deterministic local card store; no network or system data access.",
    "market_research": "Technical acceptance only. No customer or market demand has been inferred.",
    "customer_validation": "Test one local card creation and find flow; no users contacted.",
    "plan": "Compile arm64, sign privately, package, then independently unpack and rerun exact executable tests.",
    "frontend": "UI implementation is compiled with the app; no post-build mutation in this acceptance step.",
    "backend": "Local card model is compiled with the app; no post-build mutation in this acceptance step.",
    "learn": "Exact published distribution and recording need separate worker and permission checks.",
}
MAPPED_ACTIONS = frozenset({*LOCAL_NOTES, "approve", "build", "verify", "review", "finalize", "capture", "repair"})


def ref(path: Path, directory: Path) -> dict:
    return {"path": path.relative_to(directory).as_posix(), "bytes": path.stat().st_size, "sha256": digest(path)}


def persist(directory: Path, name: str, data: dict) -> str:
    raw = (json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()
    with (directory / name).open("xb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    return hashlib.sha256(raw).hexdigest()


def result(req: dict, action: str, work: Path, product: Path) -> tuple[dict, str | None]:
    ctx = req["context"]
    minimum_macos = ctx.get("minimum_macos")
    if action == "approve":
        chosen = ctx["brief"]["subject"]
        if chosen["slug"] != SUBJECT_SLUG:
            return {}, "PRIVATE_SUBJECT_NOT_APPROVED"
        return {"decision": "BUILD", "venture_slug": chosen["slug"], "selected_idea": chosen["idea"],
                "objective": "Build and privately verify the Field Cards native arm64 test app",
                "permissions": "Local files and native compiler only; no network, GUI recording or publishing",
                "success_criteria": "Add sample cards; find them by search; verify the exact arm64 app inside its signed installer"}, None
    if action in LOCAL_NOTES:
        return {"summary": LOCAL_NOTES[action], "method": "local acceptance; no model call"}, None
    if action == "build":
        output = product / f"native-day-{req['day']:02d}"
        cmd = [sys.executable, "-I", "-B", str(HERE / "native" / "build.py"), "--out", str(output), "--package-format", "zip"]
        if minimum_macos is not None:
            cmd += ["--minimum-macos", minimum_macos]
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=280)
        if p.returncode:
            # Only local build-worker diagnostics, never dashboard text or remote tool logs.
            persist(work, "build-diagnostic.json", {"exit": p.returncode, "stderr_tail": p.stderr[-3000:]})
            return {}, "NATIVE_BUILD_FAILED"
        dm = output / "FieldCards.zip"
        if not dm.is_file() or dm.resolve() != dm:
            return {}, "NATIVE_BUILD_FAILED"
        observed = json.loads(p.stdout)
        installer_sha = digest(dm)
        if observed["sha256"]["package"] != installer_sha:
            return {}, "NATIVE_BUILD_FAILED"
        proof = persist(work, "native-build.json", {**observed, "invocation_id": req["invocation_id"]})
        return {"summary": "Native compiler and private signing/packaging completed", "installer_sha256": installer_sha,
                "compiler_target": observed["compiler_target"], "build_receipt": proof}, None
    if action == "verify":
        original = product / f"native-day-{req['day']:02d}" / "FieldCards.zip"
        dm = work / "FieldCards.zip"
        if not original.is_file() or original.resolve() != original:
            return {}, "NATIVE_ARTIFACT_CHECK_FAILED"
        with original.open("rb") as src, dm.open("xb") as dest:
            shutil.copyfileobj(src, dest)
        evidence = artifact_probe(dm, work, invocation=req["invocation_id"], minimum_macos=minimum_macos)
        installer = ref(dm, work)
        if evidence["installer_sha256"] != installer["sha256"]:
            return {}, "NATIVE_ARTIFACT_CHECK_FAILED"
        proof = persist(work, "native-probe.json", evidence)
        return {"accepted": True, "summary": "Read back exact signed app ZIP, strict signature, minimum OS and arm64; ran native self-tests",
                "installer": installer, "strict_signature": True,
                "tests_receipt": proof, "signing_receipt": proof, "resources_receipt": proof,
                "runtime_targets": [{"arch": evidence["architecture"], "minimum_macos": evidence["minimum_macos"],
                                     "launched": True, "runtime_kind": evidence["runtime_kind"],
                                     "host_macos": evidence["host_macos"], "installer_sha256": evidence["installer_sha256"],
                                     "receipt": proof}]}, None
    if action == "review":
        verification = ctx["verification"]
        source = Path(ctx["verification_dir"])
        dm = source / "FieldCards.zip"
        lock = ctx["scope"]
        if (not dm.is_file() or dm.resolve() != dm or verification["installer"]["path"] != dm.name or
                digest(dm) != verification["installer"]["sha256"] or lock["slug"] != SUBJECT_SLUG):
            return {}, "NATIVE_ARTIFACT_CHECK_FAILED"
        # A separate fresh process unpacks and reruns the exact named artifact.
        review = artifact_probe(dm, work, invocation=req["invocation_id"], minimum_macos=minimum_macos)
        if review["installer_sha256"] != verification["installer"]["sha256"]:
            return {}, "NATIVE_ARTIFACT_CHECK_FAILED"
        review.update(scope_id=lock["id"], verification_id=verification["invocation_id"])
        return {"verdict": "PASS", "scope_id": lock["id"], "verification_id": verification["invocation_id"],
                "installer_sha256": review["installer_sha256"], "summary": "Independent private artifact review passed",
                "review_receipt": persist(work, "independent-native-review.json", review)}, None
    if action == "finalize":
        return {"summary": "Field Cards arm64 technical rehearsal app, signed ad hoc for private use",
                "changelog": f"## Day {req['day']} of 7\n\nCompiled a native test app and verified the exact signed installer. No public release or footage claim.\n"}, None
    if action == "capture":
        persist(work, "capture-readiness.json", {
            "job_id": ctx["video_job_id"], "package": ctx["package"], "installer_sha256": ctx["installer_sha256"],
            "surface": "no approved single-window recorder configured for this private acceptance worker",
            "capture_started": False, "motion": None, "render_started": False, "reason": "APP_WINDOW_RECORDER_UNAVAILABLE",
        })
        return {}, "APP_WINDOW_RECORDER_UNAVAILABLE"
    return {}, "WORKER_NOT_PROVISIONED"


def main() -> int:
    try:
        req = json.load(sys.stdin)
        action = sys.argv[1] if len(sys.argv) == 2 else ""
        work, product = Path(req["work_dir"]), Path(req["product_dir"])
        if (req["schema"] != "venture-loop/request-v1" or req["mode"] != "configured" or action != req["action"] or
                req["day"] != 1 or req["context"]["target_architectures"] != ["arm64"] or
                req["context"]["delivery"] != "private" or action not in MAPPED_ACTIONS or
                work != Path.cwd() or work.resolve() != work or product.resolve() != product):
            return 2
    except (ValueError, KeyError, TypeError, AttributeError):
        return 2
    try:
        output, hold = result(req, action, work, product)
    except (CheckFailed, OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        persist(work, "worker-error.json", {"error": type(exc).__name__, "message": str(exc)[:300]})
        # A failed native mount/detach could leave an effect. Exit, don't claim a benign hold.
        return 3
    envelope = {"schema": "venture-loop/result-v1", "invocation_id": req["invocation_id"],
                "status": "hold" if hold else "ok", "output": output}
    if hold:
        envelope["reason"] = hold
    print(json.dumps(envelope, ensure_ascii=False, allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
