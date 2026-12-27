"""Opt-in document text preview. A short-lived, bounded process reads bytes, never paths."""
from __future__ import annotations

import io
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import zipfile

MAX_INPUT = 12 * 1024 * 1024
MAX_OUTPUT = 32 * 1024
MAX_XML = 4 * 1024 * 1024
MIN_EXPAT_VERSION = (2, 9, 0)
PREVIEW_SLOTS = threading.BoundedSemaphore(2)
ERRORS = {
    2: "无法读取文档，请核对文件格式或使用路径",
    3: "文档含加密内容，请先提供可读取的摘录",
    4: "没有可提取的文字，请检查扫描页或改用图片",
    5: "提取的文字超限，请缩小页码范围或先摘录",
    6: "页码无效，请指定最多 12 页，如 1-3,5",
    7: "PDF 文字预览需要安装 pypdf",
    8: "文档预览资源不足，请稍后重试或先摘录",
    9: "当前运行环境 Expat XML 解析库版本过旧，已安全停用 DOCX 预览；请升级至 Python 3.14.11+（或 3.12.16+，Expat >= 2.9.0），或改用纯文本、PDF 或路径引用",
}


class _Rejected(Exception):
    pass


def _expat_version_tuple(raw: str | None = None) -> tuple[int, int, int]:
    if raw is None:
        import xml.parsers.expat
        raw = getattr(xml.parsers.expat, "EXPAT_VERSION", "")
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", str(raw or ""))
    if not match:
        return (0, 0, 0)
    major, minor, patch = (int(part) for part in match.groups())
    return (major, minor, patch)


def docx_xml_preview_supported(raw: str | None = None) -> bool:
    """Require an Expat runtime >= 2.9.0 before parsing untrusted DOCX XML."""
    return _expat_version_tuple(raw) >= MIN_EXPAT_VERSION


def pages_for(spec, total):
    if not isinstance(spec, str) or len(spec) > 96 or not re.fullmatch(
        r"[1-9]\d{0,5}(?:-[1-9]\d{0,5})?(?:,[1-9]\d{0,5}(?:-[1-9]\d{0,5})?)*", spec
    ):
        raise _Rejected(6)
    pages = []
    for block in spec.split(","):
        start, _, end = block.partition("-")
        lo, hi = int(start), int(end or start)
        if hi < lo or hi > total or len(pages) + hi - lo + 1 > 12:
            raise _Rejected(6)
        pages.extend(range(lo, hi + 1))
    if len(set(pages)) != len(pages):
        raise _Rejected(6)
    return pages


def _check_darwin_heap(limit: int = 256 * 1024**2) -> None:
    if sys.platform != "darwin":
        return
    import tracemalloc
    if tracemalloc.is_tracing():
        current, peak = tracemalloc.get_traced_memory()
        if current > limit or peak > limit:
            raise _Rejected(8)


def _pdf(data, spec):
    if not data.startswith(b"%PDF-"):
        raise _Rejected(2)
    try:
        from pypdf import PdfReader
    except ImportError:
        raise _Rejected(7) from None
    reader = PdfReader(io.BytesIO(data), strict=True)
    _check_darwin_heap()
    if reader.is_encrypted:
        raise _Rejected(3)
    blocks = []
    for page in pages_for(spec, len(reader.pages)):
        text = reader.pages[page - 1].extract_text().strip()
        _check_darwin_heap()
        if not text:
            raise _Rejected(4)
        blocks.append(f"[p. {page}]\n{text}")
        if sum(map(len, blocks)) > MAX_OUTPUT:
            raise _Rejected(5)
    return "\n\n".join(blocks)


def _docx(data):
    # Only the main WordprocessingML body. No external relationships, macros,
    # comments, deleted text, images, headers or embedded documents.
    if not docx_xml_preview_supported():
        raise _Rejected(9)
    from xml.etree import ElementTree as ET
    with zipfile.ZipFile(io.BytesIO(data)) as doc:
        entries = [e for e in doc.infolist() if e.filename == "word/document.xml"]
        if len(doc.infolist()) > 2000 or len(entries) != 1:
            raise _Rejected(2)
        item = entries[0]
        if item.flag_bits & 1:
            raise _Rejected(3)
        if item.file_size > MAX_XML or item.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise _Rejected(5)
        with doc.open(item) as f:
            xml = f.read(MAX_XML + 1)
    if len(xml) > MAX_XML:
        raise _Rejected(5)
    if b"\0" in xml or re.search(br"<!\s*(?:DOCTYPE|ENTITY)\b", xml, re.I):
        raise _Rejected(2)
    root = ET.fromstring(xml.decode("utf-8-sig"))
    w = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    body = root.find(w + "body")
    if root.tag != w + "document" or body is None:
        raise _Rejected(2)
    lines = []
    def visit(node):
        if node.tag in (w+"del", w+"moveFrom", w+"drawing", w+"object", w+"pict"):
            return
        if node.tag == w+"r" and node.find(w+"rPr/"+w+"vanish") is not None:
            return
        if node.tag == w+"t":
            lines.append(node.text or "")
        elif node.tag in (w+"br",w+"cr"):
            lines.append("\n")
        elif node.tag == w+"tab":
            lines.append("\t")
        for child in node:
            visit(child)
        if node.tag == w+"p":
            lines.append("\n")
    visit(body)
    return "".join(lines).strip()


def _darwin_memory_limit(budget: int) -> None:
    import resource
    import tracemalloc

    applied = False
    for rsrc, target in (
        (getattr(resource, "RLIMIT_CPU", None), 15),
        (getattr(resource, "RLIMIT_DATA", None), budget),
        (getattr(resource, "RLIMIT_AS", None), budget),
    ):
        if rsrc is None:
            continue
        try:
            soft, hard = resource.getrlimit(rsrc)
            active = [limit for limit in (target, soft, hard) if limit != resource.RLIM_INFINITY]
            capped = min(active) if active else target
            resource.setrlimit(rsrc, (capped, hard))
            applied = True
        except (OSError, ValueError):
            continue
    if not tracemalloc.is_tracing():
        tracemalloc.start()
    if not applied and not tracemalloc.is_tracing():
        raise _Rejected(8)


def _memory_limit():
    budget = 384 * 1024**2
    if sys.platform == "win32":
        import ctypes as c
        from ctypes import wintypes as w
        class Basic(c.Structure):
            _fields_ = [("process_time", c.c_int64), ("job_time", c.c_int64),
                        ("flags", w.DWORD), ("wmin", c.c_size_t), ("wmax", c.c_size_t),
                        ("processes", w.DWORD), ("affinity", c.c_size_t),
                        ("priority", w.DWORD), ("schedule", w.DWORD)]
        class Limits(c.Structure):
            _fields_ = [("basic", Basic), ("io", c.c_uint64 * 6), ("process_mem", c.c_size_t),
                        ("job_mem", c.c_size_t), ("peak_process", c.c_size_t), ("peak_job", c.c_size_t)]
        # This job belongs only to the disposable reader process. Its handle
        # remains open until that process exits.
        kernel = c.WinDLL("kernel32", use_last_error=True)
        kernel.CreateJobObjectW.restype = w.HANDLE
        job = w.HANDLE(kernel.CreateJobObjectW(None, None))
        limits = Limits()
        limits.basic.flags = 0x100  # JOB_OBJECT_LIMIT_PROCESS_MEMORY
        limits.process_mem = budget
        if (not job or not kernel.SetInformationJobObject(job, 9, c.byref(limits), c.sizeof(limits))
                or not kernel.AssignProcessToJobObject(job, w.HANDLE(-1))):
            raise _Rejected(8)
    elif sys.platform.startswith("linux"):
        import resource
        soft, hard = resource.getrlimit(resource.RLIMIT_AS)
        active = [limit for limit in (budget, soft, hard) if limit != resource.RLIM_INFINITY]
        resource.setrlimit(resource.RLIMIT_AS, (min(active), hard))
    elif sys.platform == "darwin":
        _darwin_memory_limit(budget)


def worker(args):
    try:
        _memory_limit()
        kind, pages = args
        data = sys.stdin.buffer.read(MAX_INPUT + 1)
        if not 0 < len(data) <= MAX_INPUT or kind not in ("pdf","docx"):
            return 2
        text = _pdf(data, pages) if kind == "pdf" else _docx(data)
        encoded = text.encode("utf-8")
        if len(encoded) > MAX_OUTPUT:
            return 5
        if not text.strip():
            return 4
        sys.stdout.buffer.write(encoded)
        sys.stdout.buffer.flush()
        return 0
    except _Rejected as exc:
        return exc.args[0]
    except MemoryError:
        return 8
    except Exception:
        return 2


def extract_document(name, data, pages=None):
    kind = Path(name).suffix.lower().lstrip(".")
    if kind not in ("pdf", "docx") or not 0 < len(data) <= MAX_INPUT:
        raise ValueError(ERRORS[2])
    if kind == "docx" and not docx_xml_preview_supported():
        raise ValueError(ERRORS[9])
    if pages is None:
        pages = "1"
    try:
        if kind == "pdf":
            pages_for(pages, 999999)
        else:
            pages = "1"
    except _Rejected:
        raise ValueError(ERRORS[6]) from None
    cmd = ([sys.executable, "--document-preview"] if getattr(sys, "frozen", False) else
           [sys.executable, "-I", "-B", str(Path(__file__).resolve())])
    if not PREVIEW_SLOTS.acquire(blocking=False):
        raise ValueError(ERRORS[8])
    try:
        from bridge_config import build_minimal_child_env

        result = subprocess.run(cmd + [kind, pages], input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                timeout=15, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                                env=build_minimal_child_env("document"))
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError(ERRORS[8]) from None
    finally:
        PREVIEW_SLOTS.release()
    if result.returncode or not 0 < len(result.stdout) <= MAX_OUTPUT:
        raise ValueError(ERRORS.get(result.returncode, ERRORS[2]))
    return result.stdout


if __name__ == "__main__":
    sys.exit(worker(sys.argv[1:]))
