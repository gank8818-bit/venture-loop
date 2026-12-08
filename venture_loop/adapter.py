"""External worker transport for Python 3.11+ on Linux and macOS.

The command file, its executables and the attempt-directory parents must be
operator-controlled. A private cwd and a reduced environment are not an OS
sandbox. Workers must stay in the new process group, run as the same user and
finish their work before issuing a receipt. Do not have another SIGCHLD handler
reap these children. The monotonic deadline covers launch and pipe I/O, but
Python's synchronous spawn and an unresponsive kernel call cannot themselves
be interrupted by that deadline. Hard parent death, an interrupt in the spawn
handshake, or a descendant that leaves the group can prevent cleanup. Killing
a worker does not roll back effects; reconcile uncertain effects externally.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import selectors
import shutil
import signal
import stat
import subprocess
import sys
import time
import tomllib
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


MAX_CONFIG_BYTES = 256 * 1024
MAX_REQUEST_BYTES = 4 * 1024 * 1024
MAX_STDOUT_BYTES = 1024 * 1024
MAX_STDERR_BYTES = 64 * 1024
MAX_REASON_CHARS = 240
_IO_CHUNK = 16 * 1024
_POLL_S = 0.05
_REAP_S = 0.25
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_RESULT_FIELDS = {"schema", "invocation_id", "status", "output"}
_PUBLIC_HOLDS = {
    "APP_WINDOW_RECORDER_UNAVAILABLE", "SCREEN_RECORDING_NOT_PREAUTHORIZED", "HOST_ARCHITECTURE_UNSUPPORTED",
    "SIGNATURE_INVALID", "NO_CURRENT_RELEASE", "CURRENT_BUILD_MISMATCH", "NO_QUALIFIED_SHORTLIST",
    "MOTION_EVIDENCE_MISSING", "MUSIC_EVIDENCE_MISSING", "VIDEO_QA_MISSING", "PREVIEW_UNAVAILABLE",
    "HARNESS_UNAVAILABLE", "WORKER_NOT_PROVISIONED", "NO_PUBLICATION_AUTHORITY", "FETCH_FAILED",
    "NATIVE_BUILD_FAILED", "NATIVE_ARTIFACT_CHECK_FAILED", "PRIVATE_SUBJECT_NOT_APPROVED",
}


class AdapterFailure(Exception):
    """An adapter fault with a log-safe reason and a dispatch uncertainty flag."""

    def __init__(self, code: str, message: str, uncertain: bool = False):
        super().__init__(message)
        self.code = code
        self.message = message
        self.uncertain = uncertain


@dataclass(frozen=True)
class _Command:
    argv: tuple[str, ...]
    timeout_s: float
    inherit_env: tuple[str, ...]


def _read_command(raw: object) -> _Command:
    required = {"argv", "timeout_s"}
    if not isinstance(raw, dict) or not required <= raw.keys() <= required | {"inherit_env"}:
        raise AdapterFailure("CONFIG_INVALID", "Each action needs argv and timeout_s; only inherit_env is optional.")
    argv = raw["argv"]
    if (not isinstance(argv, list) or not argv
            or not all(isinstance(arg, str) and "\0" not in arg for arg in argv)
            or not argv[0]):
        raise AdapterFailure("CONFIG_INVALID", "argv must be a nonempty array of literal strings with an executable first.")
    if not os.path.isabs(argv[0]) and ("/" in argv[0] or argv[0] in {".", ".."}):
        raise AdapterFailure("CONFIG_INVALID", "Use an absolute executable path or a bare PATH command name.")
    raw_timeout = raw["timeout_s"]
    try:
        timeout = float(raw_timeout) if type(raw_timeout) in (int, float) else 0.0
    except OverflowError:
        timeout = math.inf
    if not math.isfinite(timeout) or timeout <= 0:
        raise AdapterFailure("CONFIG_INVALID", "timeout_s must be a positive finite number.")
    inherit = raw.get("inherit_env", [])
    if (not isinstance(inherit, list)
            or not all(isinstance(name, str) and _ENV_NAME.fullmatch(name) for name in inherit)
            or len(inherit) != len(set(inherit))):
        raise AdapterFailure("CONFIG_INVALID", "inherit_env must be an array of unique environment variable names.")
    return _Command(tuple(argv), timeout, tuple(inherit))


class CommandAdapter:
    """Run one configured argv per execute call, with no shell or retry."""

    def __init__(self, commands: dict[str, _Command], digest: str):
        self._commands = dict(commands)
        self.actions = frozenset(commands)
        self.digest = digest

    @classmethod
    def from_file(cls, path: Path) -> CommandAdapter:
        try:
            with path.open("rb") as config:
                raw = config.read(MAX_CONFIG_BYTES + 1)
            if len(raw) > MAX_CONFIG_BYTES:
                raise AdapterFailure("CONFIG_INVALID", "Command configuration exceeds 256 KiB.")
            data = tomllib.loads(raw.decode("utf-8"))
        except (OSError, ValueError, RecursionError):
            # Parser/OS messages can include raw config values or paths.
            raise AdapterFailure("CONFIG_INVALID", "Could not load a valid UTF-8 command TOML file.") from None
        if (not data.keys() <= {"schema", "actions"}
                or type(data.get("schema")) is not int or data["schema"] != 1):
            raise AdapterFailure("CONFIG_INVALID", "Command configuration needs schema = 1 and may only define actions.")
        actions = data.get("actions", {})
        if not isinstance(actions, dict) or "" in actions:
            raise AdapterFailure("CONFIG_INVALID", "actions must be a table with nonempty action names.")
        return cls({name: _read_command(command) for name, command in actions.items()}, hashlib.sha256(raw).hexdigest())

    def execute(self, action: str, request: dict, attempt_dir: Path, stop_path: Path) -> dict:
        """Return a validated receipt, or raise a log-safe AdapterFailure.

        KeyboardInterrupt still aborts the caller. Once launch starts, the
        propagated interrupt carries uncertain=True, even during the handshake.
        """
        _check_stop(stop_path, uncertain=False)
        command = self._commands.get(action)
        if command is None:
            raise AdapterFailure("UNCONFIGURED_ACTION", "No external command is configured for this action.")
        cwd = _private_cwd(attempt_dir)
        env = _worker_env(cwd, command.inherit_env)
        executable = command.argv[0]
        if not os.path.isabs(executable):
            executable = shutil.which(executable, path=env["PATH"])
            if executable is None:
                raise AdapterFailure("SPAWN_FAILED", "Configured executable was not found on the worker PATH.")
        invocation_id, payload = _encode_request(request)
        _check_stop(stop_path, uncertain=False)
        budget = _budget(request, command.timeout_s)
        try:
            receipt = _run_worker((executable, *command.argv[1:]), cwd, env, payload, stop_path, budget)
            _check_stop(stop_path, uncertain=True)
            result = _decode_result(receipt, invocation_id)
            _check_stop(stop_path, uncertain=True)
        except AdapterFailure:
            raise
        except KeyboardInterrupt as interrupt:
            setattr(interrupt, "uncertain", True)
            raise
        except Exception:
            # Do not surface arbitrary OS/transport exceptions after dispatch.
            raise AdapterFailure("WORKER_IO", "Could not complete external worker execution.", True) from None
        return result


def _run_worker(argv: tuple[str, ...], cwd: Path, env: dict[str, str], payload: bytes,
                stop_path: Path, timeout_s: float) -> bytes:
    worker: subprocess.Popen[bytes] | None = None
    receipt: bytes | None = None
    failure: AdapterFailure | None = None
    cleaned = True
    deadline = time.monotonic() + timeout_s
    try:
        try:
            worker = subprocess.Popen(
                argv, cwd=cwd, env=env, shell=False, stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0,
                close_fds=True, start_new_session=True,
            )
        except (OSError, ValueError):
            raise AdapterFailure("SPAWN_FAILED", "Could not start the configured executable.") from None
        receipt = _exchange(worker, payload, stop_path, deadline)
    except AdapterFailure as exc:
        failure = exc
    finally:
        if worker is not None:
            try:
                cleaned = _kill_and_reap(worker)
            except KeyboardInterrupt:
                _kill_and_reap(worker)  # Try to finish cleanup before propagating Ctrl-C.
                raise

    if not cleaned:
        if failure is None:
            raise AdapterFailure("CLEANUP_FAILED", "Could not confirm external worker cleanup.", True)
        raise AdapterFailure(failure.code, failure.message + " Worker cleanup could not be confirmed.", True)
    if failure is not None:
        raise failure
    assert receipt is not None
    return receipt


def _check_stop(path: Path, *, uncertain: bool) -> None:
    try:
        path.lstat()  # Any entry, including a dangling symlink, requests STOP.
    except FileNotFoundError:
        return
    except (OSError, ValueError):
        raise AdapterFailure("STOP_CHECK_FAILED", "Could not check the STOP path.", uncertain) from None
    message = "STOP was requested after worker dispatch." if uncertain else "STOP was requested before worker dispatch."
    raise AdapterFailure("STOP_REQUESTED", message, uncertain)


def _private_cwd(attempt_dir: Path) -> Path:
    try:
        cwd = attempt_dir.absolute()
        info = cwd.lstat()
    except (OSError, ValueError):
        raise AdapterFailure("ATTEMPT_DIR_INVALID", "An existing private attempt directory is required.") from None
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise AdapterFailure("ATTEMPT_DIR_INVALID", "The attempt must be an owned directory with no group/other access.")
    return cwd


def _worker_env(cwd: Path, names: tuple[str, ...]) -> dict[str, str]:
    env = {"PATH": os.defpath, "HOME": str(cwd), "TMPDIR": str(cwd)}
    for name in names:
        value = os.environ.get(name)
        if value is not None:
            env[name] = value
    if not all(os.path.isabs(entry) for entry in env["PATH"].split(os.pathsep)):
        raise AdapterFailure("CONFIG_INVALID", "Worker PATH entries must all be nonempty and absolute.")
    return env


def _encode_request(request: dict) -> tuple[str, bytes]:
    invocation_id = request.get("invocation_id") if isinstance(request, dict) else None
    if not isinstance(invocation_id, str) or not invocation_id:
        raise AdapterFailure("REQUEST_INVALID", "The request needs a nonempty invocation ID.")
    try:
        body = json.dumps(request, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))
        payload = (body + "\n").encode("utf-8")
    except (TypeError, ValueError, OverflowError, RecursionError):
        raise AdapterFailure("REQUEST_INVALID", "The request is not encodable as UTF-8 JSON.") from None
    if len(payload) > MAX_REQUEST_BYTES:
        raise AdapterFailure("REQUEST_LIMIT", "Request exceeds 4 MiB; use scoped artifact refs, not inline bytes.")
    return invocation_id, payload


def _budget(request: dict, timeout: float) -> float:
    ctx = request.get("context")
    if not isinstance(ctx, dict) or "deadline" not in ctx:
        return timeout
    try:
        end = datetime.fromisoformat(ctx["deadline"])
        if end.tzinfo is None:
            raise ValueError
        left = end.timestamp() - time.time()
    except (TypeError, ValueError, OverflowError, OSError):
        raise AdapterFailure("REQUEST_INVALID", "The deadline must be an offset-qualified timestamp.") from None
    if left <= 0:
        raise AdapterFailure("WINDOW_CLOSED", "Admission window closed before worker launch.")
    return min(timeout, left)


if sys.platform == "darwin" and not hasattr(os, "waitid"):
    # Some macOS CPython 3.11 builds omit os.waitid. The Darwin libc call
    # has the same semantics; this is siginfo_t from Darwin's sys/signal.h.
    import ctypes

    class _DarwinSiginfo(ctypes.Structure):
        _fields_ = [
            ("si_signo", ctypes.c_int), ("si_errno", ctypes.c_int), ("si_code", ctypes.c_int),
            ("si_pid", ctypes.c_int32), ("si_uid", ctypes.c_uint32), ("si_status", ctypes.c_int),
            ("si_addr", ctypes.c_void_p), ("si_value", ctypes.c_void_p),
            ("si_band", ctypes.c_long), ("_pad", ctypes.c_ulong * 7),
        ]

    _darwin_waitid = ctypes.CDLL(None, use_errno=True).waitid
    _darwin_waitid.argtypes = (ctypes.c_int, ctypes.c_uint32, ctypes.POINTER(_DarwinSiginfo), ctypes.c_int)
    _darwin_waitid.restype = ctypes.c_int

    def _waitid(pid: int):
        info = _DarwinSiginfo()
        if _darwin_waitid(os.P_PID, pid, ctypes.byref(info), os.WEXITED | os.WNOHANG | os.WNOWAIT) != 0:
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err))
        return info
else:
    def _waitid(pid: int):
        return os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)


def _exit_status(worker: subprocess.Popen[bytes]) -> int | None:
    # WNOWAIT leaves the leader's PID reserved until we send the group signal.
    # Popen.poll()/wait() here could reap it first and let the PGID be reused.
    info = _waitid(worker.pid)
    if info is None or info.si_pid == 0:
        return None
    return info.si_status if info.si_code == os.CLD_EXITED else -info.si_status


def _exchange(worker: subprocess.Popen[bytes], payload: bytes, stop_path: Path, deadline: float) -> bytes:
    assert worker.stdin is not None and worker.stdout is not None and worker.stderr is not None
    out = bytearray()
    stderr_bytes = 0
    sent = 0
    pending = memoryview(payload)
    exit_status = None
    with selectors.DefaultSelector() as io:
        for stream, events, name in ((worker.stdin, selectors.EVENT_WRITE, "stdin"),
                                     (worker.stdout, selectors.EVENT_READ, "stdout"),
                                     (worker.stderr, selectors.EVENT_READ, "stderr")):
            os.set_blocking(stream.fileno(), False)
            io.register(stream, events, name)
        while True:
            _check_stop(stop_path, uncertain=True)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AdapterFailure("TIMEOUT", "External worker exceeded its time limit.", True)
            if exit_status is None:
                exit_status = _exit_status(worker)
            if exit_status not in (None, 0):
                raise AdapterFailure("WORKER_EXIT", "External worker did not exit successfully.", True)
            if not io.get_map():
                if exit_status == 0:
                    if sent != len(payload):
                        raise AdapterFailure("WORKER_IO", "External worker closed stdin before accepting the request.", True)
                    return bytes(out)
                time.sleep(min(remaining, _POLL_S))
                continue

            for key, _ in io.select(min(remaining, _POLL_S)):
                if key.data == "stdin":
                    try:
                        sent += os.write(key.fd, pending[sent:sent + _IO_CHUNK])
                    except BlockingIOError:
                        continue
                    except BrokenPipeError:
                        pass  # Record incomplete stdin, but preserve a nonzero exit as the cause.
                    else:
                        if sent < len(payload):
                            continue
                    io.unregister(key.fileobj)
                    key.fileobj.close()
                    continue

                try:
                    chunk = os.read(key.fd, _IO_CHUNK)
                except BlockingIOError:
                    continue
                if not chunk:
                    io.unregister(key.fileobj)
                    key.fileobj.close()
                elif key.data == "stdout":
                    if len(out) + len(chunk) > MAX_STDOUT_BYTES:
                        raise AdapterFailure("OUTPUT_LIMIT", "External worker exceeded the stdout limit.", True)
                    out.extend(chunk)
                else:
                    stderr_bytes += len(chunk)
                    if stderr_bytes > MAX_STDERR_BYTES:
                        raise AdapterFailure("OUTPUT_LIMIT", "External worker exceeded the stderr limit.", True)
    # stderr is never retained; reads above are only for backpressure and the cap.


def _kill_and_reap(worker: subprocess.Popen[bytes]) -> bool:
    clean = True
    try:
        if worker.returncode is None:
            # Don't signal an unpinned PID if something else has reaped it.
            _exit_status(worker)
            try:
                os.killpg(worker.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            except PermissionError:
                # Darwin can report EPERM for a zombie-only group while its
                # leader is pinned. Any live same-UID member is signalable.
                clean = sys.platform == "darwin" and _exit_status(worker) is not None
    except OSError:
        clean = False
    finally:
        for stream in (worker.stdin, worker.stdout, worker.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    clean = False
        try:
            worker.wait(timeout=_REAP_S)
        except (OSError, subprocess.TimeoutExpired):
            clean = False
    return clean


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate JSON key")
        obj[key] = value
    return obj


def _reject_constant(_: str) -> None:
    raise ValueError("non-JSON numeric constant")


def _finite_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("non-finite JSON number")
    return value


def _decode_result(receipt: bytes, invocation_id: str) -> dict:
    try:
        result = json.loads(receipt.decode("utf-8"), object_pairs_hook=_unique_object,
                            parse_constant=_reject_constant, parse_float=_finite_float)
        # Python's decoder accepts escaped lone surrogates. Reject them in
        # keys and values, so the accepted tree can be stored as UTF-8 JSON.
        pending = [result]
        while pending:
            item = pending.pop()
            if isinstance(item, str):
                item.encode("utf-8")
            elif isinstance(item, list):
                pending.extend(item)
            elif isinstance(item, dict):
                pending.extend(item.keys())
                pending.extend(item.values())
    except (ValueError, RecursionError):
        raise AdapterFailure("INVALID_RESULT", "External worker did not emit exactly one strict UTF-8 JSON object.", True) from None
    if (not isinstance(result, dict) or not _RESULT_FIELDS <= result.keys() <= _RESULT_FIELDS | {"reason"}
            or result["schema"] != "venture-loop/result-v1" or result["status"] not in ("ok", "hold")
            or not isinstance(result["output"], dict)):
        raise AdapterFailure("INVALID_RESULT", "External worker returned an invalid result envelope.", True)
    if not isinstance(result["invocation_id"], str) or result["invocation_id"] != invocation_id:
        raise AdapterFailure("INVALID_RESULT", "External worker result does not match the invocation ID.", True)
    reason = None
    if "reason" in result or result["status"] == "hold":
        reason = result.pop("reason", None)
        if not isinstance(reason, str) or not reason.strip() or len(reason) > MAX_REASON_CHARS:
            raise AdapterFailure("INVALID_RESULT", "External worker returned a missing or invalid result reason.", True)
    # Neither raw diagnostics nor arbitrary worker text enters the status view.
    if result["status"] == "hold":
        result["reason"] = reason if reason in _PUBLIC_HOLDS else "External worker requested a hold."
    return result
