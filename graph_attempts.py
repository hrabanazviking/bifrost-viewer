"""Durable graph-attempt identity. No process adoption, and no foreign PID signal."""
from __future__ import annotations

import json
import os
import signal
import uuid
from pathlib import Path

SCHEMA = 1


def token():
    return uuid.uuid4().hex


def birth(pid):
    """Linux boot identity + start ticks, not wall-clock or process name."""
    try:
        text = Path(f"/proc/{int(pid)}/stat").read_text()
        # comm is parenthesized and can contain spaces and ')'.
        ticks = text[text.rfind(")") + 2:].split()[19]
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        return f"{boot}:{int(ticks)}"
    except (OSError, ValueError, IndexError):
        return None


def read_state(path, defaults):
    try:
        value = json.loads(path.read_bytes())
    except FileNotFoundError:
        value = {}
    if not isinstance(value, dict):
        raise ValueError("governor state must be object")
    if type(value.get("attempt_schema", SCHEMA)) is not int or value.get("attempt_schema", SCHEMA) != SCHEMA:
        raise ValueError("unknown graph attempt state schema")
    receipts = value.get("terminal_receipts", {})
    active = value.get("active_attempt")
    if not isinstance(receipts, dict) or any(
        not isinstance(r, dict) or r.get("attempt_id") != k
        for k, r in receipts.items()
    ):
        raise ValueError("invalid terminal receipts")
    if active is not None and (not isinstance(active, dict)
                               or not isinstance(active.get("attempt_id"), str)
                               or not isinstance(active.get("fingerprint"), str)
                               or active["attempt_id"] in receipts):
        raise ValueError("invalid active graph attempt")
    return {**defaults(), **value, "attempt_schema": SCHEMA,
            "terminal_receipts": receipts, "active_attempt": active}


def reserve(state, fp):
    if state.get("active_attempt") or state.get("attempt_parked"):
        raise RuntimeError("unreconciled graph attempt")
    ident = token()
    while ident in state["terminal_receipts"]:
        ident = token()
    state["active_attempt"] = {"attempt_id": ident, "fingerprint": fp,
                               "pid": None, "pid_birth": None}
    return ident


def bind(state, ident, pid, pid_birth):
    active = state["active_attempt"]
    if active["attempt_id"] != ident or not pid_birth:
        raise RuntimeError("cannot bind graph attempt to process birth")
    active.update(pid=pid, pid_birth=pid_birth)


def matches(status, active):
    return (type(status.get("schema_version")) is int and status.get("schema_version") == SCHEMA
            and isinstance(active, dict)
            and active.get("pid_birth") is not None
            and all(status.get(k) == active.get(k)
                    for k in ("attempt_id", "fingerprint", "pid", "pid_birth")))


def receipt(state, ident, fp, outcome, rc, now, governor):
    """Mutate a single state object; caller durably publishes it atomically.

    Replaying the same attempt does not overwrite a receipt or reapply ladder.
    Unknown outcome parks all graph admission, not merely current fingerprint.
    """
    receipts = state["terminal_receipts"]
    if ident in receipts:
        return False
    active = state.get("active_attempt")
    if not active or active["attempt_id"] != ident or active["fingerprint"] != fp:
        raise RuntimeError("terminal receipt does not own active attempt")
    if outcome not in ("done", "failed", "stalled", "uncertain"):
        raise ValueError("unknown outcome")
    if outcome == "uncertain":
        state["attempt_parked"] = ident
    elif state.get("fp") == fp:
        if outcome == "done":
            governor.record_success(state, fp, now)
        else:
            governor.record_failure(state, fp, outcome, now, key=ident)
    receipts[ident] = {**active, "outcome": outcome, "returncode": rc,
                       "finished_at": now}
    state["active_attempt"] = None
    return True


def park_reason(state, statuses):
    if state.get("active_attempt"):
        return "unreconciled prior graph attempt; operator review required"
    if state.get("attempt_parked"):
        return "uncertain graph attempt; operator review required"
    for status in statuses:
        if (not isinstance(status, dict) or not isinstance(status.get("running"), bool)
                or status.get("running") is True
                or ("schema_version" in status and
                    (type(status["schema_version"]) is not int or status["schema_version"] != SCHEMA))):
            return "unreconciled legacy graph status; operator review required"
    return None


def _pidfd_api():
    """Prefer Python's pair; use Linux libc wrappers when either is absent.

    glibc 2.36+ exposes these syscalls; resolve both symbols before opening
    a handle. Never guess architecture-specific syscall numbers or use kill(pid).
    """
    open_fd = getattr(os, "pidfd_open", None)
    send = getattr(signal, "pidfd_send_signal", None)
    if callable(open_fd) and callable(send):
        return open_fd, send
    import sys
    if sys.platform != "linux":
        raise OSError("Linux pidfd unavailable")
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    open_impl = libc.pidfd_open
    open_impl.argtypes = [ctypes.c_int, ctypes.c_uint]
    open_impl.restype = ctypes.c_int
    send_impl = libc.pidfd_send_signal
    send_impl.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint]
    send_impl.restype = ctypes.c_int

    def open_fd(pid):
        fd = open_impl(pid, 0)
        if fd < 0:
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err))
        return fd

    def send(fd, sig):
        if send_impl(fd, sig, None, 0) != 0:
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err))

    return open_fd, send


def kill_owned(proc, active, status, timeout=5):
    """Signal only an exact, currently owned process with a kernel PID handle.

    No pidfd support, PID reuse, stale status, missing birth, or uncertain
    signal/reap -> no kill receipt. Never adopts a prior viewer's child.
    """
    if (not matches(status, active) or proc is None
            or proc.pid != active["pid"] or proc.poll() is not None
            or birth(proc.pid) != active["pid_birth"]):
        return "no owned process to kill"
    try:
        open_fd, send = _pidfd_api()
        fd = open_fd(proc.pid)
        try:
            if proc.poll() is not None or birth(proc.pid) != active["pid_birth"]:
                return "no owned process to kill"
            send(fd, signal.SIGKILL)
            rc = proc.wait(timeout=timeout)
        finally:
            os.close(fd)
    except (AttributeError, OSError, TimeoutError):
        return "termination unconfirmed; no kill recorded"
    except Exception:
        return "termination unconfirmed; no kill recorded"
    return "reaped" if rc == -signal.SIGKILL else "no owned process to kill"
