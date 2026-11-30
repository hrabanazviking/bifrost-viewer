"""Bifrost LibreOffice adapter: bounded headless conversion + UNO prototype (S-013).

Roadmap slice S-013 (Phase 6 -- document editing; roadmap sections
9.3 options B + C and 19 S-013; verification = macros disabled,
timeouts enforced; Phase 6 exit needs sandboxed conversions,
Reader-to-Writer roundtrip, format fidelity tests and a reversible
round-trip).

Design (mirrors scripts/workspace.py / watchtower.py style):
* Option B (headless conversion service): ``convert()`` runs the
  system ``soffice`` binary as a SUBPROCESS -- never a shell -- with
  ``--headless --norestore --nolockcheck --convert-to <fmt>`` inside
  a per-job sandbox temp dir. The input is COPIED into the sandbox;
  the original file is never opened in place and never written.
  The LibreOffice profile is a dedicated throwaway profile inside
  the sandbox, created fresh per job, whose
  ``registrymodifications.xcu`` pins ``MacroSecurityLevel`` to 3
  (the strictest level: macros are never executed unless signed by
  a trusted author, and no trusted authors are configured) -- so
  document macros are DISABLED for every conversion.
* Bounds: a hard subprocess timeout (the whole process group is
  killed on expiry -> stable code ``conversion_timeout``), an input
  size cap (default 25 MB -> ``input_too_large``) and a format
  allowlist (``format_not_allowed``). The soffice binary is resolved
  via ``BIFROST_SOFFICE_BIN`` or ``shutil.which('soffice')``; no
  address of any kind is hardcoded anywhere in this module.
* Option C (UNO integration) -- REAL but bounded prototype:
  ``read_document_metadata()`` starts a throwaway headless
  LibreOffice with a UNO *pipe* bridge (named pipe only -- no
  socket, no listener on any network interface), drives it from a
  UNO-capable Python interpreter (the system ``python3``, resolved
  via ``BIFROST_UNO_PYTHON`` / ``shutil.which``; the repo venv may
  not ship the ``uno`` module and this module says so honestly via
  ``probe()``), reads document properties + text statistics, then
  tears the whole process group down. Any failure raises
  ``LibreOfficeError`` with code ``uno_unavailable`` /
  ``uno_failed`` -- a UNO run is never faked.
* Errors are :class:`LibreOfficeError` with a stable ``.code``,
  mirroring ``WorkspaceError`` / ``WatchtowerError``.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from collections import Counter
from pathlib import Path
from typing import Any

MAX_INPUT_BYTES = 25 * 1024 * 1024
DEFAULT_TIMEOUT_S = 60

INPUT_FORMATS = ("txt", "md", "odt", "docx", "docm", "rtf", "html", "htm", "pdf")
TARGET_FORMATS = ("odt", "docx", "pdf", "html", "txt", "rtf")
TEXT_TARGET_FORMATS = ("txt", "md")

# soffice --convert-to filter specs (plain names work for the office
# formats; text output needs the encoded-text filter pinned to UTF-8).
_CONVERT_TO = {
    "odt": "odt",
    "docx": "docx",
    "pdf": "pdf",
    "html": "html",
    "rtf": "rtf",
    "txt": "txt:Text (encoded):UTF8",
}
_EXT_FOR_TARGET = {"html": "html", "txt": "txt"}

_PROFILE_XCU = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry" xmlns:xs="http://www.w3.org/2001/XMLSchema" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
 <item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop></item>
</oor:items>
"""

_UNO_CLIENT = '''
import json, sys, time
import uno
from com.sun.star.beans import PropertyValue
pipe_name, file_url = sys.argv[1], sys.argv[2]
ctx = uno.getComponentContext()
resolver = ctx.ServiceManager.createInstanceWithContext(
    "com.sun.star.bridge.UnoUrlResolver", ctx)
remote = None
deadline = time.time() + 20
while time.time() < deadline:
    try:
        remote = resolver.resolve(
            "uno:pipe,name=%s;urp;StarOffice.ComponentContext" % pipe_name)
        break
    except Exception:
        time.sleep(0.5)
if remote is None:
    raise RuntimeError("UNO pipe bridge did not come up")
desktop = remote.ServiceManager.createInstanceWithContext(
    "com.sun.star.frame.Desktop", remote)
props = (PropertyValue("Hidden", 0, True, 0),
         PropertyValue("ReadOnly", 0, True, 0),
         PropertyValue("MacroExecutionMode", 0, 0, 0))
doc = desktop.loadComponentFromURL(file_url, "_blank", 0, props)
if doc is None:
    raise RuntimeError("document failed to load via UNO")
try:
    dp = doc.getDocumentProperties()
    out = {"title": dp.Title or "", "author": dp.Author or "",
           "subject": dp.Subject or "", "description": dp.Description or "",
           "keywords": list(dp.Keywords or []),
           "language": getattr(getattr(dp, "Language", None), "Language", "") or ""}
    try:
        text = doc.Text.String
        out["char_count"] = len(text)
        out["word_count"] = len(text.split())
    except Exception:
        out["char_count"] = None
        out["word_count"] = None
    try:
        out["page_count"] = doc.getCurrentController().PageCount
    except Exception:
        out["page_count"] = None
    print(json.dumps(out))
finally:
    doc.close(True)
'''


class LibreOfficeError(Exception):
    """Error with a stable machine-readable code."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def resolve_soffice_bin() -> str | None:
    configured = os.environ.get("BIFROST_SOFFICE_BIN")
    if configured:
        return configured
    return shutil.which("soffice")


def macro_security_profile_xcu() -> str:
    """The registrymodifications.xcu that disables document macros.

    MacroSecurityLevel 3 is LibreOffice's strictest setting: macros
    run only when signed by a trusted author; the fresh per-job
    profile configures no trusted authors, so document macros are
    effectively disabled for every conversion / UNO session.
    """
    return _PROFILE_XCU


def build_profile(profile_dir: Path) -> Path:
    """Create a fresh dedicated LibreOffice profile with macros off."""
    user_dir = Path(profile_dir) / "user"
    user_dir.mkdir(parents=True, exist_ok=True)
    (user_dir / "registrymodifications.xcu").write_text(
        _PROFILE_XCU, encoding="utf-8")
    return Path(profile_dir)


def _kill_group(proc: subprocess.Popen) -> None:
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except Exception:
            pass
    try:
        proc.wait(timeout=10)
    except Exception:
        pass


def _check_input(input_path: Path) -> str:
    if not input_path.is_file():
        raise LibreOfficeError("input_not_found",
                               f"no such regular file: {input_path}")
    ext = input_path.suffix.lower().lstrip(".")
    if ext not in INPUT_FORMATS:
        raise LibreOfficeError(
            "format_not_allowed",
            f"input format {ext!r} not in allowlist {INPUT_FORMATS}")
    size = input_path.stat().st_size
    cap = int(os.environ.get("BIFROST_LO_MAX_INPUT_BYTES", MAX_INPUT_BYTES))
    if size > cap:
        raise LibreOfficeError(
            "input_too_large", f"input is {size} bytes; cap is {cap}")
    return ext


def convert(input_path: Path | str, target_format: str, *,
            out_dir: Path | str | None = None,
            timeout_s: float = DEFAULT_TIMEOUT_S) -> dict[str, Any]:
    """Convert one file headlessly inside a per-job sandbox.

    Returns {output_path, target_format, size, sha256, source_format}.
    The original file is copied into the sandbox and never modified.
    When ``out_dir`` is None the output lives in a fresh temp dir the
    caller owns; otherwise it is copied into ``out_dir``.
    """
    target = str(target_format or "").lower().lstrip(".")
    if target not in TARGET_FORMATS:
        raise LibreOfficeError(
            "format_not_allowed",
            f"target format {target!r} not in allowlist {TARGET_FORMATS}")
    src = Path(input_path).expanduser()
    source_format = _check_input(src)
    soffice = resolve_soffice_bin()
    if not soffice:
        raise LibreOfficeError("soffice_not_found",
                               "no soffice binary on PATH (or BIFROST_SOFFICE_BIN)")
    sandbox = Path(tempfile.mkdtemp(prefix="bifrost-lo-"))
    try:
        work_in = sandbox / "in"
        work_out = sandbox / "out"
        work_in.mkdir(); work_out.mkdir()
        staged = work_in / src.name
        shutil.copyfile(src, staged)  # copy only; original untouched
        profile = build_profile(sandbox / "profile")
        cmd = [soffice, "--headless", "--norestore", "--nolockcheck",
               "--nologo", "--nofirststartwizard",
               f"-env:UserInstallation=file://{profile}",
               "--convert-to", _CONVERT_TO[target],
               "--outdir", str(work_out), str(staged)]
        proc = subprocess.Popen(cmd, cwd=str(sandbox),
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, start_new_session=True)
        try:
            stdout, stderr = proc.communicate(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            _kill_group(proc)
            raise LibreOfficeError(
                "conversion_timeout",
                f"soffice exceeded timeout of {timeout_s}s and was killed") from None
        if proc.returncode != 0:
            raise LibreOfficeError(
                "conversion_failed",
                f"soffice exited {proc.returncode}: {(stderr or stdout or '').strip()[:400]}")
        out_ext = _EXT_FOR_TARGET.get(target, target)
        produced = work_out / f"{staged.stem}.{out_ext}"
        if not produced.is_file():
            candidates = [p for p in work_out.iterdir() if p.is_file()]
            if len(candidates) != 1:
                raise LibreOfficeError(
                    "conversion_failed",
                    f"expected one output file, found {[p.name for p in candidates]}")
            produced = candidates[0]
        data = produced.read_bytes()
        if out_dir is not None:
            dest_dir = Path(out_dir).expanduser()
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest = dest_dir / produced.name
            shutil.copyfile(produced, dest)
            final = dest
        else:
            keep = Path(tempfile.mkdtemp(prefix="bifrost-lo-out-"))
            final = keep / produced.name
            shutil.copyfile(produced, final)
        return {"output_path": str(final), "target_format": target,
                "source_format": source_format, "size": len(data),
                "sha256": hashlib.sha256(data).hexdigest()}
    finally:
        shutil.rmtree(sandbox, ignore_errors=True)


def extract_text(path: Path | str) -> str:
    """Convert a document to UTF-8 text in the sandbox; return the text."""
    result = convert(path, "txt")
    out = Path(result["output_path"])
    try:
        return out.read_text(encoding="utf-8", errors="replace").lstrip("\ufeff")
    finally:
        shutil.rmtree(out.parent, ignore_errors=True)


def _uno_python() -> str | None:
    configured = os.environ.get("BIFROST_UNO_PYTHON")
    candidates = [configured, sys.executable, shutil.which("python3")]
    seen: set[str] = set()
    for cand in candidates:
        if not cand or cand in seen:
            continue
        seen.add(cand)
        try:
            run = subprocess.run([cand, "-c", "import uno"],
                                 capture_output=True, timeout=15)
            if run.returncode == 0:
                return cand
        except Exception:
            continue
    return None


def uno_available() -> bool:
    return _uno_python() is not None


def probe() -> dict[str, Any]:
    """Truthful availability probe: soffice version + UNO import status."""
    soffice = resolve_soffice_bin()
    available = bool(soffice) and Path(soffice).exists() if soffice else False
    version = None
    if available:
        try:
            run = subprocess.run([soffice, "--version"], capture_output=True,
                                 text=True, timeout=15)
            text = (run.stdout or run.stderr or "").strip()
            version = text or None
        except Exception:
            version = None
    uno_py = _uno_python()
    in_process = False
    try:
        import uno  # noqa: F401
        in_process = True
    except Exception:
        in_process = False
    return {"available": bool(available), "version": version,
            "soffice_bin": soffice if available else None,
            "uno_importable": uno_py is not None,
            "uno_python": uno_py, "uno_in_process": in_process}


def read_document_metadata(path: Path | str, *,
                           timeout_s: float = 60) -> dict[str, Any]:
    """Read document metadata through a bounded UNO pipe bridge.

    Starts a throwaway headless soffice (dedicated macro-disabled
    profile, named-pipe UNO bridge only -- no network listener),
    loads the document read-only/hidden with macro execution mode 0
    (never execute), reads properties + text statistics, and tears
    the process group down. Raises ``uno_unavailable`` when no
    UNO-capable Python exists and ``uno_failed`` on any bridge error.
    """
    src = Path(path).expanduser()
    _check_input(src)
    soffice = resolve_soffice_bin()
    if not soffice:
        raise LibreOfficeError("soffice_not_found", "no soffice binary found")
    uno_py = _uno_python()
    if uno_py is None:
        raise LibreOfficeError(
            "uno_unavailable",
            "no Python interpreter with an importable uno module was found")
    sandbox = Path(tempfile.mkdtemp(prefix="bifrost-uno-"))
    server: subprocess.Popen | None = None
    try:
        staged_dir = sandbox / "in"; staged_dir.mkdir()
        staged = staged_dir / src.name
        shutil.copyfile(src, staged)
        profile = build_profile(sandbox / "profile")
        pipe_name = f"bifrost_uno_{os.getpid()}_{uuid.uuid4().hex[:8]}"
        cmd = [soffice, "--headless", "--norestore", "--nolockcheck",
               "--nologo", "--nofirststartwizard",
               f"-env:UserInstallation=file://{profile}",
               f"--accept=pipe,name={pipe_name};urp;"]
        server = subprocess.Popen(cmd, cwd=str(sandbox),
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True, start_new_session=True)
        client = sandbox / "uno_client.py"
        client.write_text(_UNO_CLIENT, encoding="utf-8")
        file_url = "file://" + str(staged)
        try:
            run = subprocess.run([uno_py, str(client), pipe_name, file_url],
                                 capture_output=True, text=True,
                                 timeout=timeout_s, cwd=str(sandbox))
        except subprocess.TimeoutExpired:
            raise LibreOfficeError(
                "conversion_timeout",
                f"UNO metadata read exceeded timeout of {timeout_s}s") from None
        if run.returncode != 0:
            raise LibreOfficeError(
                "uno_failed",
                f"UNO client failed: {(run.stderr or '').strip()[:400]}")
        lines = [ln for ln in (run.stdout or "").splitlines() if ln.strip()]
        if not lines:
            raise LibreOfficeError("uno_failed", "UNO client returned no data")
        meta = json.loads(lines[-1])
        meta.update({"path_name": src.name,
                     "source_format": src.suffix.lower().lstrip("."),
                     "via": "uno_pipe"})
        return meta
    finally:
        if server is not None:
            _kill_group(server)
        shutil.rmtree(sandbox, ignore_errors=True)


def fidelity_report(original_text: str, recovered_text: str) -> dict[str, Any]:
    """Line-level fidelity between an original and a recovered text."""
    def norm(text: str) -> list[str]:
        lines = [ln.rstrip() for ln in (text or "").lstrip("\ufeff").splitlines()]
        while lines and not lines[-1]:
            lines.pop()
        while lines and not lines[0]:
            lines.pop(0)
        return lines
    orig, rec = norm(original_text), norm(recovered_text)
    ratio = difflib.SequenceMatcher(None, orig, rec).ratio() if (orig or rec) else 1.0
    missing = sorted((Counter(orig) - Counter(rec)).elements())
    extra = sorted((Counter(rec) - Counter(orig)).elements())
    return {"exact_match": orig == rec, "ratio": round(ratio, 6),
            "original_lines": len(orig), "recovered_lines": len(rec),
            "missing_lines": missing, "extra_lines": extra}


def roundtrip_draft(store: Any, draft_id: str, rev: int | None = None) -> dict[str, Any]:
    """Reversible Reader->Writer roundtrip for a workspace draft revision.

    draft text -> ODT (Writer) -> back to text; returns the ODT hash /
    size, the recovered text and the fidelity report. The draft and
    its revisions are only read, never modified.
    """
    draft = store.get_draft(draft_id)
    rev_no = int(rev) if rev is not None else int(draft["current_rev"])
    revision = store.get_revision(draft_id, rev_no)
    original = revision["content"]
    tmp = Path(tempfile.mkdtemp(prefix="bifrost-roundtrip-"))
    try:
        src = tmp / "draft.txt"
        src.write_text(original, encoding="utf-8")
        odt = convert(src, "odt", out_dir=tmp / "odt_out")
        recovered = extract_text(odt["output_path"])
        return {"draft_id": draft_id, "rev": rev_no,
                "odt_path_info": {"name": Path(odt["output_path"]).name,
                                  "size": odt["size"]},
                "odt_sha256": odt["sha256"], "odt_size": odt["size"],
                "recovered_text": recovered,
                "fidelity": fidelity_report(original, recovered)}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
