"""Offline contract tests; workers are only disposable local Python scripts."""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import textwrap
import time
import traceback
import unittest
from pathlib import Path
from unittest.mock import patch

from venture_loop import adapter
from venture_loop.adapter import AdapterFailure, CommandAdapter


class CommandAdapterTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix="venture-loop-worker-")
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.attempt = self.root / "attempt"
        self.attempt.mkdir(mode=0o700)
        self.stop = self.root / "STOP"
        self.config = self.root / "commands.toml"
        self.python = str(Path(sys.executable).absolute())
        self.request = {
            "schema": "venture-loop/request-v1", "invocation_id": "abc123" * 8,
            "run_id": "run-1", "campaign_id": "campaign-1", "date": "2026-12-05",
            "day": 1, "theme": "Discovery", "lane": "creation", "node": "research_node",
            "attempt": 1, "action": "research", "mode": "configured",
            "instruction": "Unicode: 研究. Literal: $(operator-only); ${TOKEN}",
            "context": {"z": True, "a": [1, "value"]}, "prior": {},
            "work_dir": str(self.attempt), "product_dir": str(self.root / "product"),
        }
        self.envelope = {"schema": "venture-loop/result-v1", "invocation_id": self.request["invocation_id"],
                         "status": "ok", "output": {}}

    def _load(self, argv, timeout=3.0, inherit=()):
        config = ("schema = 1\n[actions.research]\n"
                  f"argv = {json.dumps(argv, ensure_ascii=False)}\ntimeout_s = {timeout}\n")
        if inherit:
            config += f"inherit_env = {json.dumps(list(inherit))}\n"
        self.config.write_text(config, encoding="utf-8")
        return CommandAdapter.from_file(self.config)

    def _script(self, source, *, relative=False):
        path = (self.attempt if relative else self.root) / "worker.py"
        path.write_text(textwrap.dedent(source).lstrip("\n"), encoding="utf-8")
        return path.name if relative else str(path)

    def _worker(self, source, *args, timeout=3.0, inherit=(), relative=False):
        return self._load([self.python, "-I", "-B", self._script(source, relative=relative), *args], timeout, inherit)

    def _execute(self, commands):
        return commands.execute("research", self.request, self.attempt, self.stop)

    def _failure(self, commands, code, uncertain):
        with self.assertRaises(AdapterFailure) as caught:
            self._execute(commands)
        failure = caught.exception
        self.assertEqual(failure.code, code, failure.message)
        self.assertIs(failure.uncertain, uncertain)
        return failure

    def _emit(self, data):
        return self._worker(f"import sys\nsys.stdin.buffer.read()\nsys.stdout.buffer.write({data!r})\n")

    def _assert_leader_reaped(self):
        pid = int((self.attempt / "pid").read_text(encoding="ascii"))
        with self.assertRaises(ChildProcessError):
            os.waitpid(pid, os.WNOHANG)

    def test_canonical_request_private_cwd_and_literal_argv(self):
        literal = "${TOKEN} $(touch nonliteral); ~/other path"
        commands = self._worker('''
            import json, os, sys
            raw = sys.stdin.buffer.read().decode("utf-8")
            req = json.loads(raw)
            sys.stderr.write("bounded diagnostics are not returned")
            print(json.dumps({
                "schema": "venture-loop/result-v1", "invocation_id": req["invocation_id"],
                "status": "ok", "output": {"raw": raw, "cwd": os.getcwd(), "arg": sys.argv[1],
                    "allowed": os.environ.get("VL_ADAPTER_ALLOWED"),
                    "denied": os.environ.get("VL_ADAPTER_DENIED"),
                    "home": os.environ.get("HOME"), "tmp": os.environ.get("TMPDIR"),
                    "path": os.environ.get("PATH")},
            }))
        ''', literal, inherit=("VL_ADAPTER_ALLOWED", "VL_ADAPTER_UNSET"), relative=True)
        with patch.dict(os.environ, {"VL_ADAPTER_ALLOWED": "opt-in", "VL_ADAPTER_DENIED": "private",
                                     "PATH": ".:ambient", "HOME": "/ambient-home", "TMPDIR": "/ambient-tmp"}):
            result = self._execute(commands)
        self.assertEqual(result, dict(self.envelope, output={
            "raw": json.dumps(self.request, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n",
            "cwd": str(self.attempt.resolve()), "arg": literal, "allowed": "opt-in", "denied": None,
            "home": str(self.attempt), "tmp": str(self.attempt), "path": os.defpath,
        }))
        self.assertFalse((self.attempt / "nonliteral").exists())

    def test_resolves_bare_name_on_explicit_absolute_path(self):
        executable = Path(self.python)
        path = str(executable.parent)
        self.assertIsNotNone(shutil.which(executable.name, path=path))
        script = self._script(f"import sys\nsys.stdin.buffer.read()\nprint({json.dumps(self.envelope)!r})\n")
        commands = self._load([executable.name, "-I", "-B", script], inherit=("PATH",))
        with patch.dict(os.environ, {"PATH": path}):
            self.assertEqual(self._execute(commands), self.envelope)
        for invalid_path in (".", ":/usr/bin", "/usr/bin:", "relative:/usr/bin"):
            with self.subTest(path=invalid_path), patch.dict(os.environ, {"PATH": invalid_path}):
                self._failure(commands, "CONFIG_INVALID", False)

    def test_inert_example_holds_without_spawning(self):
        example = Path(__file__).resolve().parents[1] / "commands.example.toml"
        with patch.object(adapter.subprocess, "Popen") as launch:
            self._failure(CommandAdapter.from_file(example), "UNCONFIGURED_ACTION", False)
        launch.assert_not_called()

    def test_config_validation_is_strict_and_sanitized(self):
        bad = [b"schema=true", b"schema=2", b"schema=1\nactions=[]", b"schema=1\nextra=true", b"\xff",
               b"schema=1\nprivate_token = DONT_EXPOSE_THIS", b"#" * (adapter.MAX_CONFIG_BYTES + 1)]
        bad += [
            f"schema=1\n[actions.research]\n{source}\n".encode() for source in (
                'argv=[]\ntimeout_s=1', 'argv=["x", 1]\ntimeout_s=1',
                'argv=["./x"]\ntimeout_s=1', 'argv=["sub/x"]\ntimeout_s=1',
                'argv=["x"]', 'argv=["x"]\ntimeout_s=0', 'argv=["x"]\ntimeout_s=inf',
                'argv=["x"]\ntimeout_s=nan', 'argv=["x"]\ntimeout_s=true',
                'argv=["x"]\ntimeout_s=1\ninherit_env=["BAD=NAME"]',
                'argv=["x"]\ntimeout_s=1\ninherit_env=["PATH", "PATH"]',
                'argv=["x"]\ntimeout_s=1\nunknown="DONT_EXPOSE_THIS"',
            )
        ]
        for sample in bad:
            with self.subTest(sample=sample[:100]):
                self.config.write_bytes(sample)
                with self.assertRaises(AdapterFailure) as caught:
                    CommandAdapter.from_file(self.config)
                failure = caught.exception
                self.assertEqual(failure.code, "CONFIG_INVALID")
                self.assertIs(failure.uncertain, False)
                self.assertNotIn("DONT_EXPOSE_THIS", "".join(traceback.format_exception(failure)))

    def test_bad_preflight_never_dispatches(self):
        commands = self._load([self.python])
        absent = self.attempt / "missing"
        open_dir = self.root / "public"
        open_dir.mkdir(mode=0o700)
        open_dir.chmod(0o750)
        symlink = self.root / "symlink"
        symlink.symlink_to(self.attempt)
        with patch.object(adapter.subprocess, "Popen") as launch:
            for path in (absent, open_dir, symlink, self.config):
                with self.subTest(path=path), self.assertRaises(AdapterFailure) as caught:
                    commands.execute("research", self.request, path, self.stop)
                self.assertEqual(caught.exception.code, "ATTEMPT_DIR_INVALID")
                self.assertFalse(caught.exception.uncertain)
            self.request["instruction"] = float("nan")
            self._failure(commands, "REQUEST_INVALID", False)
        launch.assert_not_called()

    def test_missing_absolute_or_path_executable_is_not_uncertain(self):
        for executable in (str(self.root / "does-not-exist"), "venture-loop-nonexistent-test-executable"):
            with self.subTest(executable=executable):
                failure = self._failure(self._load([executable]), "SPAWN_FAILED", False)
                self.assertNotIn(executable, failure.message)

    def test_stop_before_spawn_even_if_stop_is_a_dangling_symlink(self):
        self.stop.symlink_to(self.root / "absent-stop-target")
        commands = self._load([self.python])
        with patch.object(adapter.subprocess, "Popen") as launch:
            self._failure(commands, "STOP_REQUESTED", False)
        launch.assert_not_called()

    def test_rechecks_stop_at_dispatch_after_preflight(self):
        encode = adapter._encode_request

        def request_then_stop(request):
            result = encode(request)
            self.stop.touch()
            return result

        commands = self._load([self.python])
        with patch.object(adapter, "_encode_request", request_then_stop), patch.object(adapter.subprocess, "Popen") as launch:
            self._failure(commands, "STOP_REQUESTED", False)
        launch.assert_not_called()

    def test_stop_after_dispatch_is_uncertain_and_reaps_worker(self):
        commands = self._worker('''
            import os, sys, time
            from pathlib import Path
            sys.stdin.buffer.read()
            Path("pid").write_text(str(os.getpid()), encoding="ascii")
            Path(sys.argv[1]).touch()
            time.sleep(1.5)
        ''', str(self.stop))
        failure = self._failure(commands, "STOP_REQUESTED", True)
        self.assertNotIn("cleanup could not", failure.message)
        self._assert_leader_reaped()

    def test_timeout_covers_stdin_backpressure(self):
        self.request["context"] = {"large": "x" * (2 * 1024 * 1024)}
        commands = self._worker('''
            import os, time
            from pathlib import Path
            Path("pid").write_text(str(os.getpid()), encoding="ascii")
            time.sleep(2)
        ''', timeout=0.6)
        started = time.monotonic()
        failure = self._failure(commands, "TIMEOUT", True)
        self.assertLess(time.monotonic() - started, 1.8)
        self.assertNotIn("cleanup could not", failure.message)
        self._assert_leader_reaped()

    def _group_worker(self, close_child_pipes):
        return self._worker(f'''
            import json, os, sys, time
            from pathlib import Path
            req = json.load(sys.stdin)
            Path("pid").write_text(str(os.getpid()), encoding="ascii")
            if os.fork() == 0:
                if {close_child_pipes!r}:
                    os.close(0)
                    os.close(1)
                    os.close(2)
                Path("child-ready").touch()
                time.sleep(1.5)
                Path("child-escaped").touch()
                os._exit(0)
            while not Path("child-ready").exists():
                time.sleep(0.01)
            print(json.dumps({{"schema": "venture-loop/result-v1", "invocation_id": req["invocation_id"],
                              "status": "ok", "output": {{}}}}))
        ''', timeout=0.7)

    def _assert_group_stopped(self):
        self.assertTrue((self.attempt / "child-ready").exists())
        self._assert_leader_reaped()
        # A descendant the adapter failed to kill writes a local marker and
        # then exits on its own. Tests do not signal PIDs or leak a daemon.
        time.sleep(1.6)
        self.assertFalse((self.attempt / "child-escaped").exists())

    def test_timeout_covers_descendant_holding_stdout_open(self):
        failure = self._failure(self._group_worker(False), "TIMEOUT", True)
        self.assertNotIn("cleanup could not", failure.message)
        self._assert_group_stopped()

    def test_success_still_cleans_up_descendant_with_closed_pipes(self):
        self.assertEqual(self._execute(self._group_worker(True)), self.envelope)
        self._assert_group_stopped()

    def _worker_for_exchange_fault(self, error):
        commands = self._worker('''
            import os, time
            from pathlib import Path
            Path("pid").write_text(str(os.getpid()), encoding="ascii")
            Path("ready").touch()
            time.sleep(2)
        ''')

        def fail_exchange(*_):
            until = time.monotonic() + 1.5
            while not (self.attempt / "ready").exists() and time.monotonic() < until:
                time.sleep(0.01)
            raise error

        return commands, patch.object(adapter, "_exchange", fail_exchange)

    def test_keyboard_interrupt_after_spawn_is_uncertain_and_reaps_worker(self):
        commands, fault = self._worker_for_exchange_fault(KeyboardInterrupt())
        with fault, self.assertRaises(KeyboardInterrupt) as caught:
            self._execute(commands)
        self.assertIs(getattr(caught.exception, "uncertain", None), True)
        self._assert_leader_reaped()

    def test_stop_during_cleanup_rejects_a_valid_receipt(self):
        cleanup = adapter._kill_and_reap

        def cleanup_then_stop(worker):
            result = cleanup(worker)
            self.stop.touch()
            return result

        with patch.object(adapter, "_kill_and_reap", cleanup_then_stop):
            self._failure(self._emit(json.dumps(self.envelope).encode()), "STOP_REQUESTED", True)

    def test_unexpected_transport_error_is_sanitized_and_reaps_worker(self):
        commands, fault = self._worker_for_exchange_fault(RuntimeError("PRIVATE_TRANSPORT_ERROR"))
        with fault:
            failure = self._failure(commands, "WORKER_IO", True)
        self.assertNotIn("PRIVATE_TRANSPORT_ERROR", "".join(traceback.format_exception(failure)))
        self._assert_leader_reaped()

    def test_nonzero_exit_rejects_even_valid_receipt_without_exposing_logs(self):
        secret = "PRIVATE_WORKER_LOG_MARKER"
        commands = self._worker(f'''
            import sys
            sys.stdin.buffer.read()
            print({json.dumps(self.envelope)!r})
            sys.stderr.write({secret!r})
            sys.exit(7)
        ''')
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            failure = self._failure(commands, "WORKER_EXIT", True)
        self.assertEqual(stdout.getvalue() + stderr.getvalue(), "")
        self.assertNotIn(secret, "".join(traceback.format_exception(failure)))

    def test_output_limits_on_both_pipes(self):
        for stream, limit in (("stdout", adapter.MAX_STDOUT_BYTES), ("stderr", adapter.MAX_STDERR_BYTES)):
            with self.subTest(stream=stream):
                commands = self._worker(f'''
                    import sys
                    sys.stdin.buffer.read()
                    sys.{stream}.buffer.write(b"s" * {limit + 1})
                ''')
                failure = self._failure(commands, "OUTPUT_LIMIT", True)
                self.assertIn(stream, failure.message)

    def test_accepts_stdout_and_stderr_at_limit(self):
        result = dict(self.envelope, output={"payload": ""})
        overhead = len(json.dumps(result, separators=(",", ":")).encode())
        commands = self._worker(f'''
            import sys
            sys.stdin.buffer.read()
            sys.stderr.buffer.write(b"s" * {adapter.MAX_STDERR_BYTES})
            sys.stdout.buffer.write({json.dumps(result, separators=(",", ":")).encode()!r}.replace(
                b'"payload":""', b'"payload":"' + b"p" * {adapter.MAX_STDOUT_BYTES - overhead} + b'"'))
        ''')
        self.assertEqual(len(self._execute(commands)["output"]["payload"]), adapter.MAX_STDOUT_BYTES - overhead)

    def test_invalid_result_entirely_rejected(self):
        valid = json.dumps(self.envelope).encode()
        wrong = [
            b"", b"[]", b"null", b"malformed PRIVATE_RESULT_MARKER", b"\xff", b"\xef\xbb\xbf" + valid,
            valid + b"\nPRIVATE_RESULT_MARKER", valid + b"\n{}", valid.replace(b'"output": {}', b'"output": []'),
            valid.replace(b'"output": {}', b'"output": {"x": 1, "x": 2}'),
            valid.replace(b'"output": {}', b'"output": {"x": 1, "\\u0078": 2}'),
            valid.replace(b'"output": {}', b'"output": {"n": NaN}'),
            valid.replace(b'"output": {}', b'"output": {"n": 1e999}'),
            valid.replace(b'"output": {}', b'"output": {"s": "\\ud800"}'),
            valid[:-1] + b', "status": "ok"}', valid[:-1] + b', "extra": true}',
        ]
        wrong += [json.dumps(dict(self.envelope, **update)).encode() for update in (
            {"invocation_id": 13}, {"invocation_id": self.request["invocation_id"].upper()},
            {"schema": "venture-loop/result-v2"}, {"status": "HOLD"}, {"status": []},
            {"status": "hold"}, {"status": "hold", "reason": "  "},
            {"status": "hold", "reason": "R" * (adapter.MAX_REASON_CHARS + 1)},
            {"reason": None}, {"reason": 1},
        )]
        for data in wrong:
            with self.subTest(receipt=data[:150]):
                failure = self._failure(self._emit(data), "INVALID_RESULT", True)
                self.assertNotIn("PRIVATE_RESULT_MARKER", "".join(traceback.format_exception(failure)))

    def test_expired_window_fails_before_dispatch(self):
        commands = self._load([self.python])
        self.request["context"]["deadline"] = "2000-01-01T00:00:00Z"
        with patch.object(adapter.subprocess, "Popen") as launch:
            self._failure(commands, "WINDOW_CLOSED", False)
        launch.assert_not_called()

    def test_inert_protocol_example_preserves_known_hold(self):
        path = Path(__file__).resolve().parents[1] / "adapters" / "hold_worker.py"
        commands = self._load([self.python, "-I", "-B", str(path)])
        self.assertEqual(commands.actions, {"research"})
        self.assertEqual(self._execute(commands), dict(self.envelope, status="hold", reason="WORKER_NOT_PROVISIONED"))

    def test_valid_hold_does_not_forward_worker_run_reason(self):
        secret = "PRIVATE_WORKER_REASON_MARKER"
        hold = dict(self.envelope, status="hold", output={"state": "blocked"}, reason=secret)
        result = self._execute(self._emit(json.dumps(hold).encode() + b"\n \t"))
        self.assertEqual(result, dict(hold, reason="External worker requested a hold."))
        optional = dict(self.envelope, reason=secret)
        self.assertEqual(self._execute(self._emit(json.dumps(optional).encode())), self.envelope)


if __name__ == "__main__":
    unittest.main()
