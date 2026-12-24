"""Report refusals at worker and command boundaries, including swallowed ones."""
from __future__ import annotations

from dataclasses import asdict
import io
import json
import os
import sys
from uuid import UUID

from cdumm import fork_policy as policy


def checkpoint() -> int:
    records = policy.blocked_actions()
    return records[-1].sequence if records else 0


def run_cli(command):
    start = checkpoint()
    minimum = 2 if sys.argv[1:2] == ["bisect"] else 1
    error = None
    try:
        result = command()
    except BaseException as exc:
        records = policy.blocked_actions(start)
        if not records:
            raise
        result = exc.code if isinstance(exc, SystemExit) else None
        if isinstance(exc, Exception) and not isinstance(exc, policy.PolicyRefusal):
            error = f"{type(exc).__name__}: {exc}"
    else:
        records = policy.blocked_actions(start)
        if not records:
            return result

    lines = [" ".join((record.message, *record.paths)) for record in records]
    if error:
        lines.append(error)
    for line in lines:
        print(line.replace("\r", r"\r").replace("\n", r"\n"), file=sys.stderr)
    raise SystemExit(max(minimum, result if isinstance(result, int) else 0))


class _Diagnostics(io.TextIOBase):
    """Forward prints to stderr without giving libraries ownership of it."""

    def __init__(self, pipe):
        super().__init__()
        stream = sys.stderr
        self._stream = stream if stream is not pipe and policy.valid_text_stream(stream) else None

    def write(self, text):
        if self._stream is not None:
            try:
                try:
                    self._stream.write(text)
                except UnicodeEncodeError:
                    # GUI libraries can print Unicode banners on legacy consoles.
                    self._stream.write(text.encode("ascii", "backslashreplace").decode("ascii"))
            except (OSError, ValueError):
                self._stream = None
        return len(text)

    def flush(self):
        if self._stream is not None:
            try:
                self._stream.flush()
            except (OSError, ValueError):
                self._stream = None


class WorkerReport:
    """Hold terminal messages until dispatch and the final guard check finish."""

    def __init__(self):
        self._pipe = sys.stdout
        self.sequence = checkpoint()
        self.blocked = []
        self.errors = []
        self.done = None
        self.probe_failed = False
        self.broken = False
        self.tag = {}
        run_id = os.environ.get("CDUMM_RUN_ID")
        if run_id:
            try:
                UUID(run_id)
            except ValueError:
                pass
            else:
                self.tag["run_id"] = run_id

    def _collect(self):
        for record in policy.blocked_actions(self.sequence):
            self.sequence = record.sequence
            self.blocked.append(asdict(record))
            self.errors.append(record.message)

    def _error(self, message):
        # Keep errors interleaved with refusals in the order they occurred.
        before = self.sequence
        self._collect()
        if self.sequence == before or self.errors[-1] != message:
            self.errors.append(message)

    def _write(self, line):
        if self.broken:
            return
        try:
            self._pipe.write(line + "\n")
            self._pipe.flush()
        except (OSError, ValueError, AttributeError):
            self.broken = True

    def emit(self, obj):
        if self.broken:
            return
        kind = obj.get("type")
        if kind == "error":
            self._error(str(obj.get("msg") or "Worker failed"))
            return
        if kind == "done":
            if self.done is not None:
                self._error("Worker sent multiple done messages")
                return
            if obj.get("ok", True) is not True:
                if not self.self_check or obj["ok"] is not False:
                    self._error("Worker reported an unsuccessful result")
                    return
                self.probe_failed = True
            obj = {"ok": True, **obj}
        try:
            # Escaped JSON is also UTF-8 on Windows pipes with a legacy encoding.
            line = json.dumps(obj | self.tag, allow_nan=False)
        except (TypeError, ValueError, RecursionError) as exc:
            self._error(f"Unserializable worker result: {exc}")
            return
        if kind == "done":
            self.done = line
        else:
            self._write(line)

    def run(self, dispatch, args):
        self.self_check = args[:1] == ["self_check"]
        code = 0
        sys.stdout = _Diagnostics(self._pipe)
        try:
            dispatch(args)
        except SystemExit as exc:
            code = exc.code
        except BaseException as exc:
            self._error(str(exc) or type(exc).__name__)
        finally:
            # A worker runs once. Never expose the pipe to exit handlers or
            # let interpreter shutdown retry a failed flush.
            sys.stdout = None

        self._collect()
        if code not in (None, 0) and not (self.probe_failed and code == 1) and not self.errors:
            self.errors.append(f"Worker exited with {code}")
        if self.done is None and not self.errors:
            self.errors.append("Worker ended without done")
        if self.errors:
            self._write(json.dumps({"type": "error", "msg": "\n".join(self.errors),
                                    "blocked": self.blocked, **self.tag}))
        else:
            self._write(self.done)
        if self.broken or self.errors or self.probe_failed:
            raise SystemExit(1)
