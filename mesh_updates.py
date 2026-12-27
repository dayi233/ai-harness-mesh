"""Local version update checker, Ed25519 signature verifier, and Stage-and-Restart updater.

Design principles:
- Zero auto-download or auto-execution: checking, downloading, and restarting are user-controlled.
- Pure local reads in `get_update_status()` so `/api/overview` never blocks on network I/O.
- Fail-closed Ed25519 signature verification over `SHA256SUMS.txt` using pinned release public key,
  followed by full-archive and per-file SHA-256 verification before staging or applying.
- Safe Stage-and-Restart flow for standalone Windows builds (`AI-Harness-Mesh.exe`):
  streams & verifies in background -> creates DB & binary backup -> swaps files after clean exit
  with automatic rollback on error -> relaunches the updated binary.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse
from zipfile import BadZipFile, ZipFile

from bridge_config import (
    APP_VERSION,
    ROOT,
    STATE_DIR,
    is_frozen_binary,
    is_symlink_or_junction,
    load_overrides,
    local_process_lock,
    save_overrides,
    system_exe,
)

DEFAULT_UPDATE_REPO = "dayi233/ai-harness-mesh"
DEFAULT_CACHE_TTL_SECONDS = 6 * 3600
FORCED_CHECK_COOLDOWN_SECONDS = 5.0
MAX_API_RESPONSE_BYTES = 512 * 1024
MAX_CACHE_BYTES = 128 * 1024
MAX_SUMS_BYTES = 64 * 1024
MAX_SIG_BYTES = 4 * 1024
MAX_ARCHIVE_BYTES = 200 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 400 * 1024 * 1024
MAX_ARCHIVE_ENTRIES = 500
MAX_NOTES_CHARS = 1200
HTTP_TIMEOUT_SECONDS = 6.0
DOWNLOAD_TIMEOUT_SECONDS = 30.0
DOWNLOAD_WALL_DEADLINE_SECONDS = 300.0
SMALL_DOWNLOAD_WALL_DEADLINE_SECONDS = 30.0

# Pinned Ed25519 release signing public key (32-byte raw public key, Base64).
# Private key is kept offline outside this repository (`~/.ai-harness-mesh-release-keys/release-ed25519.key`).
TRUSTED_RELEASE_PUBLIC_KEY_B64 = "BZ+9P4lQA08veCucH9d1oqQlmPyFyTN5Yft/ipjAQHA="

VALID_NOTIFY_MODES = ("banner", "button_only", "off")
VALID_SNOOZE_DAYS = (0, 7, 30, 90, 365)

_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}/[A-Za-z0-9_.-]{1,100}$")
_SEMVER_RE = re.compile(r"^[vV]?(\d{1,5})\.(\d{1,5})\.(\d{1,5})$")
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_SHA256_LINE_RE = re.compile(r"^([0-9a-fA-F]{64})\s{1,2}\*?([A-Za-z0-9._-]+)$")
_WIN_RESERVED_NAMES = frozenset(
    {
        "con", "prn", "aux", "nul",
        *(f"com{i}" for i in range(1, 10)),
        *(f"lpt{i}" for i in range(1, 10)),
    }
)
_TRUSTED_ASSET_HOSTS = frozenset(
    {
        "github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
    }
)

# Live in-memory staging progress and single-flight check lock
_STAGE_LOCK = threading.Lock()
_CHECK_LOCK = threading.Lock()
_LAST_FORCED_CHECK_MONOTONIC = 0.0
_STAGE_PROGRESS: Dict[str, Any] = {
    "state": "idle",  # idle | downloading | verifying | ready | applying | error
    "version": "",
    "percent": 0,
    "bytes_downloaded": 0,
    "bytes_total": 0,
    "message": "",
    "error": "",
}


# ---------------------------------------------------------------------------
# Pure-Python RFC 8032 Ed25519 verifier (zero-dependency fallback when
# `cryptography` is not installed in a minimal source checkout)
# ---------------------------------------------------------------------------
_ED_P = 2**255 - 19
_ED_L = 2**252 + 27742317777372353535851937790883648493
_ED_D = (-121665 * pow(121666, _ED_P - 2, _ED_P)) % _ED_P
_ED_I = pow(2, (_ED_P - 1) // 4, _ED_P)
_ED_BY = (4 * pow(5, _ED_P - 2, _ED_P)) % _ED_P
_ED_IDENTITY = (0, 1, 1, 0)


def _ed_xrecover(y: int) -> Optional[int]:
    xx = (y * y - 1) * pow(_ED_D * y * y + 1, _ED_P - 2, _ED_P) % _ED_P
    x = pow(xx, (_ED_P + 3) // 8, _ED_P)
    if (x * x - xx) % _ED_P != 0:
        x = (x * _ED_I) % _ED_P
    if (x * x - xx) % _ED_P != 0:
        return None
    if x % 2 != 0:
        x = _ED_P - x
    return x


_ED_BX = _ed_xrecover(_ED_BY)
_ED_B = (_ED_BX, _ED_BY, 1, (_ED_BX * _ED_BY) % _ED_P)


def _ed_point_add(p1: Tuple[int, int, int, int], p2: Tuple[int, int, int, int]) -> Tuple[int, int, int, int]:
    x1, y1, z1, t1 = p1
    x2, y2, z2, t2 = p2
    a = ((y1 - x1) * (y2 - x2)) % _ED_P
    b = ((y1 + x1) * (y2 + x2)) % _ED_P
    c = (2 * _ED_D * t1 * t2) % _ED_P
    d = (2 * z1 * z2) % _ED_P
    e = (b - a) % _ED_P
    f = (d - c) % _ED_P
    g = (d + c) % _ED_P
    h = (b + a) % _ED_P
    return ((e * f) % _ED_P, (g * h) % _ED_P, (f * g) % _ED_P, (e * h) % _ED_P)


def _ed_scalarmult(pt: Tuple[int, int, int, int], e: int) -> Tuple[int, int, int, int]:
    q = _ED_IDENTITY
    while e > 0:
        if e & 1:
            q = _ed_point_add(q, pt)
        pt = _ed_point_add(pt, pt)
        e >>= 1
    return q


def _ed_decode_point(raw: bytes) -> Optional[Tuple[int, int, int, int]]:
    if len(raw) != 32:
        return None
    y = int.from_bytes(raw, "little")
    sign = y >> 255
    y &= (1 << 255) - 1
    if y >= _ED_P:
        return None
    x = _ed_xrecover(y)
    if x is None:
        return None
    if x == 0 and sign == 1:
        return None
    if (x & 1) != sign:
        x = _ED_P - x
    return (x, y, 1, (x * y) % _ED_P)


def _ed_point_equal(p1: Tuple[int, int, int, int], p2: Tuple[int, int, int, int]) -> bool:
    if (p1[0] * p2[2] - p2[0] * p1[2]) % _ED_P != 0:
        return False
    if (p1[1] * p2[2] - p2[1] * p1[2]) % _ED_P != 0:
        return False
    return True


def _ed_is_small_order(pt: Tuple[int, int, int, int]) -> bool:
    return _ed_point_equal(_ed_scalarmult(pt, 8), _ED_IDENTITY)


def _ed25519_verify_pure(public_key: bytes, message: bytes, signature: bytes) -> bool:
    if len(public_key) != 32 or len(signature) != 64:
        return False
    r_bytes = signature[:32]
    s = int.from_bytes(signature[32:], "little")
    if s == 0 or s >= _ED_L:
        return False
    pt_a = _ed_decode_point(public_key)
    pt_r = _ed_decode_point(r_bytes)
    if pt_a is None or pt_r is None:
        return False
    if _ed_is_small_order(pt_a) or _ed_is_small_order(pt_r):
        return False
    h = int.from_bytes(hashlib.sha512(r_bytes + public_key + message).digest(), "little") % _ED_L
    lhs = _ed_scalarmult(_ED_B, s)
    rhs = _ed_point_add(pt_r, _ed_scalarmult(pt_a, h))
    return _ed_point_equal(lhs, rhs)


def verify_ed25519_signature(public_key: bytes, message: bytes, signature: bytes) -> bool:
    """Verify a raw 64-byte Ed25519 signature using a 32-byte raw public key."""
    if not isinstance(public_key, (bytes, bytearray)) or len(public_key) != 32:
        return False
    if not isinstance(signature, (bytes, bytearray)) or len(signature) != 64:
        return False
    pt_a = _ed_decode_point(bytes(public_key))
    pt_r = _ed_decode_point(bytes(signature[:32]))
    s = int.from_bytes(bytes(signature[32:]), "little")
    if pt_a is None or pt_r is None or s == 0 or s >= _ED_L:
        return False
    if _ed_is_small_order(pt_a) or _ed_is_small_order(pt_r):
        return False
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        from cryptography.exceptions import InvalidSignature

        try:
            Ed25519PublicKey.from_public_bytes(bytes(public_key)).verify(bytes(signature), bytes(message))
            return True
        except (InvalidSignature, ValueError):
            return False
    except ImportError:
        return _ed25519_verify_pure(bytes(public_key), bytes(message), bytes(signature))


def parse_signature_file(raw_sig: bytes) -> Optional[bytes]:
    """Strictly decode `SHA256SUMS.txt.sig` into a 64-byte raw Ed25519 signature."""
    if not raw_sig or len(raw_sig) > MAX_SIG_BYTES:
        return None
    try:
        text = raw_sig.decode("ascii").strip()
    except UnicodeDecodeError:
        return None
    lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    if len(lines) != 1:
        return None
    token = lines[0]
    if not token.startswith("ed25519:"):
        return None
    b64_part = token.split(":", 1)[1].strip()
    if not b64_part:
        return None
    try:
        sig_bytes = base64.b64decode(b64_part, validate=True)
    except Exception:
        return None
    return sig_bytes if len(sig_bytes) == 64 else None


def verify_sha256sums_signature(
    sums_bytes: bytes,
    sig_file_bytes: bytes,
    *,
    public_key_b64: str = TRUSTED_RELEASE_PUBLIC_KEY_B64,
) -> bool:
    """Verify `SHA256SUMS.txt.sig` over exact `SHA256SUMS.txt` bytes."""
    sig_bytes = parse_signature_file(sig_file_bytes)
    if sig_bytes is None:
        return False
    try:
        pub_bytes = base64.b64decode(public_key_b64.strip(), validate=True)
    except Exception:
        return False
    return verify_ed25519_signature(pub_bytes, sums_bytes, sig_bytes)


def sign_sha256sums_bytes(
    sums_bytes: bytes,
    private_key_pem: bytes,
    *,
    password: Optional[bytes] = None,
) -> Tuple[str, str]:
    """Sign `SHA256SUMS.txt` bytes using an offline Ed25519 PEM private key.

    Returns `(sig_file_text, public_key_b64)`.
    """
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    priv = serialization.load_pem_private_key(private_key_pem, password=password)
    if not isinstance(priv, Ed25519PrivateKey):
        raise ValueError("Signing key must be an Ed25519 private key")
    sig = priv.sign(sums_bytes)
    pub_raw = priv.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    pub_b64 = base64.b64encode(pub_raw).decode("ascii")
    sig_b64 = base64.b64encode(sig).decode("ascii")
    sig_text = f"# AI Harness Mesh Ed25519 Release Signature\ned25519:{sig_b64}\n"
    return sig_text, pub_b64


def parse_sha256sums(
    sums_bytes: bytes,
    *,
    expected_repo: Optional[str] = None,
    expected_version: Optional[str] = None,
) -> Dict[str, str]:
    """Strictly parse `SHA256SUMS.txt` into `{filename: lowercase_sha256}`."""
    if not sums_bytes or len(sums_bytes) > MAX_SUMS_BYTES:
        raise ValueError("SHA256SUMS.txt 大小无效")
    try:
        text = sums_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("SHA256SUMS.txt 编码无效") from exc
    out: Dict[str, str] = {}
    seen_casefold = set()
    headers: Dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#"):
            hdr = line[1:].strip()
            if ":" in hdr:
                k, v = hdr.split(":", 1)
                headers[k.strip().lower()] = v.strip()
            continue
        m = _SHA256_LINE_RE.fullmatch(line)
        if not m:
            raise ValueError("SHA256SUMS.txt 包含无法识别的格式行")
        digest, fname = m.group(1).lower(), m.group(2).strip()
        low = fname.casefold()
        if low in seen_casefold:
            raise ValueError("SHA256SUMS.txt 包含重复文件名条目")
        seen_casefold.add(low)
        out[fname] = digest
    if not out:
        raise ValueError("SHA256SUMS.txt 为空")
    if expected_repo and "repo" in headers and headers["repo"].lower() != expected_repo.lower():
        raise ValueError("SHA256SUMS.txt 声明的仓库与当前更新源不匹配")
    if expected_version and "version" in headers and headers["version"] != expected_version:
        raise ValueError("SHA256SUMS.txt 声明的版本与目标版本不匹配")
    return out


# ---------------------------------------------------------------------------
# Filesystem, path containment, cache & URL validation helpers
# ---------------------------------------------------------------------------
def _is_reparse_or_symlink(path: Path) -> bool:
    try:
        if not os.path.lexists(path):
            return False
        os.lstat(path)
        return is_symlink_or_junction(path)
    except OSError:
        return True


def _assert_no_reparse_ancestors(target: Path, stop_at: Path) -> None:
    cur = target
    stop_res = stop_at.resolve()
    while True:
        if os.path.lexists(cur) and _is_reparse_or_symlink(cur):
            raise ValueError("拒绝操作符号链接或目录联接")
        try:
            if cur.resolve() == stop_res:
                break
        except OSError:
            pass
        if cur.parent == cur:
            break
        cur = cur.parent


def _validate_rel_file_path(rel: Any) -> str:
    if not isinstance(rel, str) or not rel or len(rel) > 260:
        raise ValueError("更新包内文件路径无效")
    if "\\" in rel or rel.startswith("/") or ":" in rel or _CTRL_RE.search(rel):
        raise ValueError("更新包含有非法路径项")
    parts = rel.split("/")
    for part in parts:
        if not part or part in (".", ".."):
            raise ValueError("更新包含有非法路径项")
        if part.endswith((" ", ".")):
            raise ValueError("更新包含有非法的 Windows 文件名尾字符")
        stem = part.split(".", 1)[0].lower()
        if stem in _WIN_RESERVED_NAMES:
            raise ValueError("更新包含有 Windows 保留设备文件名")
    return rel


def validate_repo_slug(raw: Any) -> str:
    text = str(raw or "").strip()
    if not text:
        return DEFAULT_UPDATE_REPO
    if not _REPO_RE.fullmatch(text):
        raise ValueError("更新仓库格式无效，应为 owner/repo")
    owner, repo = text.split("/", 1)
    if owner in (".", "..") or repo in (".", "..") or ".." in text:
        raise ValueError("更新仓库格式无效，应为 owner/repo")
    return text


def parse_semver(raw: Any) -> Optional[Tuple[int, int, int]]:
    text = str(raw or "").strip()
    m = _SEMVER_RE.fullmatch(text)
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def format_semver(parts: Tuple[int, int, int]) -> str:
    return f"{parts[0]}.{parts[1]}.{parts[2]}"


def is_newer_version(latest: Any, current: Any = APP_VERSION) -> bool:
    lp = parse_semver(latest)
    cp = parse_semver(current)
    if lp is None or cp is None:
        return False
    return lp > cp


def _clean_text(value: Any, limit: int = 240) -> str:
    s = _CTRL_RE.sub("", str(value or "")).replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(s) > limit:
        return s[: limit - 1].rstrip() + "…"
    return s


def validate_github_release_url(url: Any, repo: str, *, download_only: bool = False) -> str:
    raw = str(url or "").strip()
    if not raw or len(raw) > 512 or any(ord(c) < 32 or c.isspace() for c in raw):
        return ""
    if "\\" in raw or "%" in raw:
        return ""
    parsed = urlparse(raw)
    if parsed.scheme != "https" or (parsed.hostname or "").lower() != "github.com":
        return ""
    if parsed.username or parsed.password or parsed.port is not None or parsed.query or parsed.fragment:
        return ""
    repo_esc = re.escape(repo)
    if download_only:
        pat = rf"^/{repo_esc}/releases/download/[vV]?\d{{1,5}}\.\d{{1,5}}\.\d{{1,5}}/[A-Za-z0-9._-]+$"
    else:
        pat = rf"^/{repo_esc}/releases/(?:tag/[vV]?\d{{1,5}}\.\d{{1,5}}\.\d{{1,5}}|download/[vV]?\d{{1,5}}\.\d{{1,5}}\.\d{{1,5}}/[A-Za-z0-9._-]+|latest)$"
    if not re.fullmatch(pat, parsed.path, re.IGNORECASE):
        return ""
    return raw


class _StrictGitHubApiRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urlparse(newurl)
        if (
            parsed.scheme != "https"
            or (parsed.hostname or "").lower() != "api.github.com"
            or parsed.username
            or parsed.password
            or parsed.port is not None
        ):
            raise urllib.error.HTTPError(newurl, code, "Redirect to untrusted host blocked", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class _StrictGitHubAssetRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urlparse(newurl)
        host = (parsed.hostname or "").lower()
        if (
            parsed.scheme != "https"
            or host not in _TRUSTED_ASSET_HOSTS
            or parsed.username
            or parsed.password
            or parsed.port is not None
        ):
            raise urllib.error.HTTPError(newurl, code, "Asset redirect to untrusted host blocked", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _default_fetcher(repo: str) -> Dict[str, Any]:
    url = f"https://api.github.com/repos/{repo}/releases/latest"
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"AI-Harness-Mesh/{APP_VERSION}",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        method="GET",
    )
    opener = urllib.request.build_opener(_StrictGitHubApiRedirectHandler())
    with opener.open(req, timeout=HTTP_TIMEOUT_SECONDS) as resp:
        raw = resp.read(MAX_API_RESPONSE_BYTES + 1)
        if len(raw) > MAX_API_RESPONSE_BYTES:
            raise ValueError("更新元数据响应超过安全大小上限")
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("更新元数据格式无效")
        return data


def _default_download_bytes(
    url: str,
    repo: str,
    max_bytes: int,
    on_progress: Optional[Callable[[int, int], None]] = None,
) -> bytes:
    safe_url = validate_github_release_url(url, repo, download_only=True)
    if not safe_url:
        raise ValueError("下载地址不在官方 GitHub Release 允许范围内")
    req = urllib.request.Request(
        safe_url,
        headers={"User-Agent": f"AI-Harness-Mesh/{APP_VERSION}"},
        method="GET",
    )
    opener = urllib.request.build_opener(_StrictGitHubAssetRedirectHandler())
    deadline = time.monotonic() + SMALL_DOWNLOAD_WALL_DEADLINE_SECONDS
    with opener.open(req, timeout=DOWNLOAD_TIMEOUT_SECONDS) as resp:
        total = 0
        try:
            total = int(resp.headers.get("Content-Length") or "0")
        except ValueError:
            total = 0
        if total > max_bytes:
            raise ValueError("下载文件超过安全大小上限")
        chunks: List[bytes] = []
        downloaded = 0
        while True:
            if time.monotonic() > deadline:
                raise TimeoutError("下载超时，请稍后重试")
            chunk = resp.read(65536)
            if not chunk:
                break
            downloaded += len(chunk)
            if downloaded > max_bytes:
                raise ValueError("下载文件超过安全大小上限")
            chunks.append(chunk)
            if on_progress:
                on_progress(downloaded, total)
        return b"".join(chunks)


def _default_download_to_file(
    url: str,
    repo: str,
    dest_path: Path,
    max_bytes: int,
    on_progress: Optional[Callable[[int, int], None]] = None,
) -> Tuple[str, int]:
    """Stream asset directly to an O_CREAT|O_EXCL private file while computing SHA-256."""
    safe_url = validate_github_release_url(url, repo, download_only=True)
    if not safe_url:
        raise ValueError("下载地址不在官方 GitHub Release 允许范围内")
    req = urllib.request.Request(
        safe_url,
        headers={"User-Agent": f"AI-Harness-Mesh/{APP_VERSION}"},
        method="GET",
    )
    opener = urllib.request.build_opener(_StrictGitHubAssetRedirectHandler())
    deadline = time.monotonic() + DOWNLOAD_WALL_DEADLINE_SECONDS
    hasher = hashlib.sha256()
    downloaded = 0
    fd = os.open(dest_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "wb") as out_fh, opener.open(req, timeout=DOWNLOAD_TIMEOUT_SECONDS) as resp:
        total = 0
        try:
            total = int(resp.headers.get("Content-Length") or "0")
        except ValueError:
            total = 0
        if total > max_bytes:
            raise ValueError("下载文件超过安全大小上限")
        while True:
            if time.monotonic() > deadline:
                raise TimeoutError("更新包下载超时，请稍后重试")
            chunk = resp.read(65536)
            if not chunk:
                break
            downloaded += len(chunk)
            if downloaded > max_bytes:
                raise ValueError("下载文件超过安全大小上限")
            out_fh.write(chunk)
            hasher.update(chunk)
            if on_progress:
                on_progress(downloaded, total)
    return hasher.hexdigest().lower(), downloaded


def _updates_dir(state_dir: Optional[Path] = None) -> Path:
    base = Path(state_dir) if state_dir is not None else STATE_DIR
    return base / "updates"


def _cache_path(state_dir: Optional[Path] = None) -> Path:
    base = Path(state_dir) if state_dir is not None else STATE_DIR
    return base / "update-check.json"


def _staged_manifest_path(state_dir: Optional[Path] = None) -> Path:
    return _updates_dir(state_dir) / "staged.json"


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(262144), b""):
            h.update(block)
    return h.hexdigest().lower()


def _load_json_safe(path: Path) -> Dict[str, Any]:
    if not os.path.lexists(path) or _is_reparse_or_symlink(path) or not path.is_file():
        return {}
    try:
        if path.stat().st_size > MAX_CACHE_BYTES:
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_json_atomic(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if _is_reparse_or_symlink(path.parent) or (os.path.lexists(path) and _is_reparse_or_symlink(path)):
        raise ValueError("拒绝写入符号链接或重解析点文件")
    tmp = path.with_name(f".{path.name}-{secrets.token_hex(6)}.tmp")
    try:
        fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _write_exclusive_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if _is_reparse_or_symlink(path.parent) or os.path.lexists(path):
        raise ValueError("拒绝覆写已存在或符号链接目标文件")
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)


def _load_cache(state_dir: Optional[Path] = None) -> Dict[str, Any]:
    return _load_json_safe(_cache_path(state_dir))


def _save_cache(payload: Dict[str, Any], state_dir: Optional[Path] = None) -> None:
    _save_json_atomic(_cache_path(state_dir), payload)


def _load_valid_staged(
    state_dir: Optional[Path] = None,
    current_version: str = APP_VERSION,
    *,
    public_key_b64: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Return verified staged manifest only if release proof bundle & payload re-verify under pinned key."""
    manifest = _load_json_safe(_staged_manifest_path(state_dir))
    if not manifest:
        return None
    ver = str(manifest.get("version") or "").strip()
    if not ver or not is_newer_version(ver, current_version):
        return None
    payload_dir_raw = str(manifest.get("payload_dir") or "").strip()
    repo_raw = str(manifest.get("repo") or DEFAULT_UPDATE_REPO).strip()
    try:
        repo = validate_repo_slug(repo_raw)
    except ValueError:
        return None
    if not payload_dir_raw:
        return None
    upd_root_raw = _updates_dir(state_dir)
    if _is_reparse_or_symlink(upd_root_raw):
        return None
    upd_root = upd_root_raw.resolve()
    payload_dir = Path(payload_dir_raw)
    stage_parent = payload_dir.parent
    try:
        _assert_no_reparse_ancestors(payload_dir, upd_root)
        resolved = payload_dir.resolve()
        if not resolved.is_relative_to(upd_root) or stage_parent.resolve() == upd_root:
            return None
        files, file_hashes, _zip_sha = _verify_release_proof_bundle(
            stage_parent,
            ver,
            repo=repo,
            public_key_b64=public_key_b64 or TRUSTED_RELEASE_PUBLIC_KEY_B64,
        )
        for rel in files:
            clean_rel = _validate_rel_file_path(rel)
            expected_h = str(file_hashes.get(clean_rel) or "").lower()
            if not re.fullmatch(r"[0-9a-f]{64}", expected_h):
                return None
            fpath = resolved / clean_rel
            if not fpath.is_file() or _is_reparse_or_symlink(fpath) or not fpath.resolve().is_relative_to(resolved):
                return None
    except Exception:
        return None
    return {
        **manifest,
        "repo": repo,
        "files": files,
        "file_hashes": file_hashes,
        "exe_sha256": file_hashes["AI-Harness-Mesh.exe"],
    }


def _extract_release_snapshot(raw: Dict[str, Any], repo: str, checked_at: float) -> Dict[str, Any]:
    if raw.get("draft") is True or raw.get("prerelease") is True:
        return {
            "repo": repo,
            "checked_at": checked_at,
            "latest_version": "",
            "tag_name": "",
            "release_name": "",
            "release_url": "",
            "release_notes": "",
            "published_at": "",
            "windows_zip_name": "",
            "windows_zip_url": "",
            "sha256_url": "",
            "sig_url": "",
            "last_error": "",
        }
    tag_name = _clean_text(raw.get("tag_name"), 48)
    parsed = parse_semver(tag_name)
    if parsed is None:
        raise ValueError("远端发布版本号格式不受支持")
    latest_version = format_semver(parsed)
    release_url = validate_github_release_url(raw.get("html_url"), repo, download_only=False)
    if not release_url:
        release_url = f"https://github.com/{repo}/releases/tag/v{latest_version}"

    expected_win_name = f"ai-harness-mesh-{latest_version}-windows-x64.zip"
    win_name = ""
    win_url = ""
    sha_url = ""
    sig_url = ""
    assets = raw.get("assets")
    if isinstance(assets, list):
        for asset in assets[:40]:
            if not isinstance(asset, dict):
                continue
            aname = _clean_text(asset.get("name"), 120)
            aurl = validate_github_release_url(asset.get("browser_download_url"), repo, download_only=True)
            if not aurl:
                continue
            low = aname.lower()
            if low == expected_win_name.lower():
                win_name = expected_win_name
                win_url = aurl
            elif not sha_url and low == "sha256sums.txt":
                sha_url = aurl
            elif not sig_url and low == "sha256sums.txt.sig":
                sig_url = aurl

    return {
        "repo": repo,
        "checked_at": checked_at,
        "latest_version": latest_version,
        "tag_name": tag_name,
        "release_name": _clean_text(raw.get("name") or tag_name, 120),
        "release_url": release_url,
        "release_notes": _clean_text(raw.get("body"), MAX_NOTES_CHARS),
        "published_at": _clean_text(raw.get("published_at"), 40),
        "windows_zip_name": win_name,
        "windows_zip_url": win_url,
        "sha256_url": sha_url,
        "sig_url": sig_url,
        "last_error": "",
    }


def _env_disabled() -> bool:
    return os.environ.get("AI_BRIDGE_DISABLE_UPDATE_CHECK", "").strip().lower() in ("1", "true", "yes")


def _can_hot_update_runtime() -> bool:
    return bool(is_frozen_binary() and os.name == "nt")


def _set_stage_progress(**kwargs: Any) -> None:
    with _STAGE_LOCK:
        _STAGE_PROGRESS.update(kwargs)


def _snapshot_stage_progress() -> Dict[str, Any]:
    with _STAGE_LOCK:
        return dict(_STAGE_PROGRESS)


def get_update_status(
    *,
    state_dir: Optional[Path] = None,
    overrides: Optional[Dict[str, Any]] = None,
    current_version: str = APP_VERSION,
    now: Optional[float] = None,
    can_hot_update: Optional[bool] = None,
    public_key_b64: Optional[str] = None,
) -> Dict[str, Any]:
    """Return cached update status & visibility flags without performing any network I/O."""
    ts = time.time() if now is None else float(now)
    cfg_ov = load_overrides() if overrides is None else overrides
    repo = DEFAULT_UPDATE_REPO

    notify_mode = str(cfg_ov.get("update_notify_mode") or "banner").strip().lower()
    if notify_mode not in VALID_NOTIFY_MODES:
        notify_mode = "banner"

    try:
        snooze_until = float(cfg_ov.get("update_snooze_until") or 0.0)
    except (TypeError, ValueError):
        snooze_until = 0.0
    snoozed = snooze_until > ts

    skipped_version = ""
    raw_skip = cfg_ov.get("update_skipped_version")
    if raw_skip:
        sp = parse_semver(raw_skip)
        if sp is not None:
            skipped_version = format_semver(sp)

    cache = _load_cache(state_dir)
    if cache.get("repo") and str(cache.get("repo")).lower() != repo.lower():
        cache = {}

    checked_at = 0.0
    try:
        checked_at = float(cache.get("checked_at") or 0.0)
    except (TypeError, ValueError):
        checked_at = 0.0

    latest_raw = cache.get("latest_version") or ""
    latest_parts = parse_semver(latest_raw)
    latest_version = format_semver(latest_parts) if latest_parts else ""
    update_available = bool(latest_version and is_newer_version(latest_version, current_version))
    skipped = bool(update_available and skipped_version and latest_version == skipped_version)

    release_url = validate_github_release_url(cache.get("release_url"), repo, download_only=False)
    win_url = validate_github_release_url(cache.get("windows_zip_url"), repo, download_only=True)
    sha_url = validate_github_release_url(cache.get("sha256_url"), repo, download_only=True)
    sig_url = validate_github_release_url(cache.get("sig_url"), repo, download_only=True)
    if update_available and not release_url:
        release_url = f"https://github.com/{repo}/releases/latest"

    staged = _load_valid_staged(
        state_dir=state_dir,
        current_version=current_version,
        public_key_b64=public_key_b64,
    )
    staged_version = str(staged.get("version") or "") if staged else ""
    prog = _snapshot_stage_progress()
    if staged and prog["state"] == "idle":
        prog = {
            "state": "ready",
            "version": staged_version,
            "percent": 100,
            "bytes_downloaded": int(staged.get("zip_bytes") or 0),
            "bytes_total": int(staged.get("zip_bytes") or 0),
            "message": f"v{staged_version} 已通过 Ed25519 签名与 SHA-256 校验，重启即可完成更新",
            "error": "",
        }
    elif not staged and prog["state"] == "ready":
        prog = {
            "state": "idle",
            "version": "",
            "percent": 0,
            "bytes_downloaded": 0,
            "bytes_total": 0,
            "message": "",
            "error": "",
        }

    eff_can_hot = _can_hot_update_runtime() if can_hot_update is None else bool(can_hot_update)
    expected_zip = f"ai-harness-mesh-{latest_version}-windows-x64.zip" if latest_version else ""
    win_name = _clean_text(cache.get("windows_zip_name"), 120) if (update_available and win_url) else ""
    has_signed_assets = bool(win_url and sha_url and sig_url and win_name == expected_zip)
    can_stage_now = bool(eff_can_hot and update_available and has_signed_assets)
    restart_ready = bool(eff_can_hot and staged_version and is_newer_version(staged_version, current_version))

    effective_latest = latest_version if update_available else (staged_version if restart_ready else latest_version)

    disabled_by_env = _env_disabled()
    show_quick_button = bool((update_available and not skipped) or restart_ready)
    show_banner = bool(((update_available and not skipped) or restart_ready) and not snoozed and notify_mode == "banner")
    should_auto_check = bool(
        not disabled_by_env
        and notify_mode != "off"
        and not snoozed
        and (checked_at <= 0 or (ts - checked_at) >= DEFAULT_CACHE_TTL_SECONDS)
    )

    return {
        "current_version": current_version,
        "latest_version": effective_latest,
        "tag_name": _clean_text(cache.get("tag_name"), 48) if update_available else "",
        "release_name": _clean_text(cache.get("release_name"), 120) if update_available else "",
        "release_url": release_url if update_available else "",
        "release_notes": _clean_text(cache.get("release_notes"), MAX_NOTES_CHARS) if update_available else "",
        "published_at": _clean_text(cache.get("published_at"), 40) if update_available else "",
        "windows_zip_name": win_name,
        "windows_zip_url": win_url if update_available else "",
        "sha256_url": sha_url if update_available else "",
        "sig_url": sig_url if update_available else "",
        "update_available": update_available or restart_ready,
        "skipped": skipped and not restart_ready,
        "skipped_version": skipped_version,
        "snoozed": snoozed,
        "snooze_until": snooze_until if snoozed else 0,
        "notify_mode": notify_mode,
        "show_quick_button": show_quick_button,
        "show_banner": show_banner,
        "should_auto_check": should_auto_check,
        "checked_at": checked_at,
        "repo": repo,
        "last_error": _clean_text(cache.get("last_error"), 200),
        "disabled_by_env": disabled_by_env,
        "can_hot_update": eff_can_hot,
        "has_signed_assets": has_signed_assets,
        "can_stage_now": can_stage_now,
        "restart_ready": restart_ready,
        "staged_version": staged_version,
        "install_state": prog,
    }


def check_for_updates(
    *,
    force: bool = False,
    fetcher: Optional[Callable[[str], Dict[str, Any]]] = None,
    state_dir: Optional[Path] = None,
    overrides: Optional[Dict[str, Any]] = None,
    current_version: str = APP_VERSION,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """Check GitHub Releases for a newer version and persist cache atomically."""
    global _LAST_FORCED_CHECK_MONOTONIC
    with _CHECK_LOCK:
        ts = time.time() if now is None else float(now)
        cfg_ov = load_overrides() if overrides is None else overrides
        status_before = get_update_status(
            state_dir=state_dir, overrides=cfg_ov, current_version=current_version, now=ts
        )
        if _env_disabled() and fetcher is None:
            return {"ok": False, "error": "环境变量已禁用更新检查", "update_status": status_before}

        if not force:
            if status_before["notify_mode"] == "off" or status_before["snoozed"]:
                return {"ok": True, "cached": True, "skipped_check": True, "update_status": status_before}
            if status_before["checked_at"] > 0 and (ts - status_before["checked_at"]) < DEFAULT_CACHE_TTL_SECONDS:
                return {"ok": True, "cached": True, "update_status": status_before}
        elif fetcher is None:
            mono = time.monotonic()
            if _LAST_FORCED_CHECK_MONOTONIC > 0 and (mono - _LAST_FORCED_CHECK_MONOTONIC) < FORCED_CHECK_COOLDOWN_SECONDS:
                return {"ok": True, "cached": True, "throttled": True, "update_status": status_before}
            _LAST_FORCED_CHECK_MONOTONIC = mono

        repo = status_before["repo"]
        fetch_fn = fetcher or _default_fetcher
        try:
            raw = fetch_fn(repo)
            if not isinstance(raw, dict):
                raise ValueError("更新元数据格式无效")
            snap = _extract_release_snapshot(raw, repo, ts)
            _save_cache(snap, state_dir=state_dir)
            status_after = get_update_status(
                state_dir=state_dir, overrides=cfg_ov, current_version=current_version, now=ts
            )
            return {"ok": True, "cached": False, "update_status": status_after}
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                snap = {
                    "repo": repo,
                    "checked_at": ts,
                    "latest_version": "",
                    "tag_name": "",
                    "release_name": "",
                    "release_url": "",
                    "release_notes": "",
                    "published_at": "",
                    "windows_zip_name": "",
                    "windows_zip_url": "",
                    "sha256_url": "",
                    "sig_url": "",
                    "last_error": "",
                }
                try:
                    _save_cache(snap, state_dir=state_dir)
                except Exception:
                    pass
                status_after = get_update_status(
                    state_dir=state_dir, overrides=cfg_ov, current_version=current_version, now=ts
                )
                return {"ok": True, "cached": False, "no_release": True, "update_status": status_after}
            err_msg = f"无法连接更新源 (HTTP {exc.code})"
        except Exception:
            err_msg = "无法连接更新源，请检查网络后重试"

        existing = _load_cache(state_dir)
        if existing.get("repo") and str(existing.get("repo")).lower() != repo.lower():
            existing = {}
        existing["repo"] = repo
        existing["checked_at"] = ts
        existing["last_error"] = err_msg
        try:
            _save_cache(existing, state_dir=state_dir)
        except Exception:
            pass
        status_after = get_update_status(
            state_dir=state_dir, overrides=cfg_ov, current_version=current_version, now=ts
        )
        return {"ok": False, "error": err_msg, "update_status": status_after}


def save_update_preferences(
    payload: Dict[str, Any],
    *,
    state_dir: Optional[Path] = None,
    current_version: str = APP_VERSION,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """Validate and persist user update notification preferences (repo is pinned and immutable over HTTP)."""
    if not isinstance(payload, dict):
        raise ValueError("更新偏好参数无效")
    if "update_repo" in payload:
        raise ValueError("出于安全限制，更新源仓库已固定为官方仓库，不允许通过接口修改")
    ts = time.time() if now is None else float(now)
    patch: Dict[str, Any] = {}

    if "notify_mode" in payload and payload["notify_mode"] is not None:
        mode = str(payload["notify_mode"]).strip().lower()
        if mode not in VALID_NOTIFY_MODES:
            raise ValueError("不支持的更新提醒模式")
        patch["update_notify_mode"] = mode

    if "snooze_days" in payload and payload["snooze_days"] is not None:
        raw_days = payload["snooze_days"]
        if isinstance(raw_days, bool) or not isinstance(raw_days, (int, float)):
            raise ValueError("暂缓天数无效")
        days = int(raw_days)
        if days not in VALID_SNOOZE_DAYS:
            raise ValueError("暂缓天数仅支持 0、7、30、90 或 365 天")
        patch["update_snooze_until"] = (ts + days * 86400) if days > 0 else None

    if "skip_version" in payload:
        raw_skip = payload["skip_version"]
        if raw_skip is None or str(raw_skip).strip() == "":
            patch["update_skipped_version"] = None
        else:
            parsed = parse_semver(raw_skip)
            if parsed is None:
                raise ValueError("版本号格式无效")
            patch["update_skipped_version"] = format_semver(parsed)

    if payload.get("reset_reminders") is True:
        patch["update_snooze_until"] = None
        patch["update_skipped_version"] = None
        if "update_notify_mode" not in patch:
            patch["update_notify_mode"] = "banner"

    updated = save_overrides(patch) if patch else load_overrides()
    return {
        "ok": True,
        "update_status": get_update_status(
            state_dir=state_dir, overrides=updated, current_version=current_version, now=ts
        ),
    }


# ---------------------------------------------------------------------------
# Stage (Stream Download + Ed25519 Verify + SHA-256 Verify + Safe Extract)
# ---------------------------------------------------------------------------
def _inspect_release_zip(
    zip_path: Path,
    expected_version: str,
    dest_payload_dir: Optional[Path] = None,
) -> Tuple[List[str], Dict[str, str]]:
    """Validate `ai-harness-mesh-<ver>-windows-x64.zip`, optionally extract it, and hash every file."""
    expected_prefix = f"ai-harness-mesh-{expected_version}-windows-x64/"
    dest_resolved: Optional[Path] = None
    if dest_payload_dir is not None:
        if os.path.lexists(dest_payload_dir):
            if _is_reparse_or_symlink(dest_payload_dir):
                raise ValueError("暂存目录存在非法符号链接")
            shutil.rmtree(dest_payload_dir)
        dest_payload_dir.mkdir(parents=True, exist_ok=True)
        if _is_reparse_or_symlink(dest_payload_dir):
            raise ValueError("暂存目录存在非法符号链接")
        dest_resolved = dest_payload_dir.resolve()

    extracted_rel: List[str] = []
    file_hashes: Dict[str, str] = {}
    seen_casefold = set()
    actual_total_bytes = 0
    pkg_json_bytes: Optional[bytes] = None

    try:
        with ZipFile(zip_path, "r") as zf:
            infos = zf.infolist()
            if not infos or len(infos) > MAX_ARCHIVE_ENTRIES:
                raise ValueError("更新包文件数量异常")
            for info in infos:
                unix_mode = (info.external_attr >> 16) & 0o170000
                if unix_mode not in (0, 0o100000, 0o040000):
                    raise ValueError("更新包包含不受支持的特殊文件或符号链接项")
                name = info.filename
                if "\\" in name or name.startswith("/") or ":" in name or ".." in name.split("/"):
                    raise ValueError("更新包含有非法路径项")
                if not name.startswith(expected_prefix):
                    raise ValueError("更新包顶层目录结构与版本号不一致")
                rel = name[len(expected_prefix):]
                if not rel or rel.endswith("/"):
                    continue
                clean_rel = _validate_rel_file_path(rel)
                cf = clean_rel.casefold()
                if cf in seen_casefold:
                    raise ValueError("更新包包含重复或大小写冲突的文件路径")
                seen_casefold.add(cf)

                out_fh = None
                if dest_resolved is not None:
                    out_path = (dest_resolved / clean_rel).resolve()
                    if not out_path.is_relative_to(dest_resolved):
                        raise ValueError("更新包路径越界")
                    out_path.parent.mkdir(parents=True, exist_ok=True)
                    _assert_no_reparse_ancestors(out_path.parent, dest_resolved)
                    out_fh = out_path.open("wb")

                hasher = hashlib.sha256()
                pkg_chunks: Optional[List[bytes]] = [] if clean_rel == "dsh-plugin-harness-bridge/package.json" else None
                try:
                    with zf.open(info, "r") as src:
                        while True:
                            chunk = src.read(65536)
                            if not chunk:
                                break
                            actual_total_bytes += len(chunk)
                            if actual_total_bytes > MAX_UNCOMPRESSED_BYTES:
                                raise ValueError("更新包解压体积超过安全上限")
                            if out_fh is not None:
                                out_fh.write(chunk)
                            if pkg_chunks is not None:
                                pkg_chunks.append(chunk)
                            hasher.update(chunk)
                finally:
                    if out_fh is not None:
                        out_fh.close()
                if pkg_chunks is not None:
                    pkg_json_bytes = b"".join(pkg_chunks)
                extracted_rel.append(clean_rel)
                file_hashes[clean_rel] = hasher.hexdigest().lower()
    except BadZipFile as exc:
        raise ValueError("更新压缩包损坏") from exc

    if "AI-Harness-Mesh.exe" not in file_hashes:
        raise ValueError("更新包缺少核心可执行文件 AI-Harness-Mesh.exe")
    if "dsh-plugin-harness-bridge/package.json" not in file_hashes or "dsh-plugin-harness-bridge/lib/index.js" not in file_hashes:
        raise ValueError("更新包缺少内置 DSH 插件文件")
    if dest_resolved is not None:
        exe_path = dest_resolved / "AI-Harness-Mesh.exe"
        if not exe_path.is_file() or exe_path.stat().st_size < 16:
            raise ValueError("更新包缺少核心可执行文件 AI-Harness-Mesh.exe")
    try:
        pkg_meta = json.loads((pkg_json_bytes or b"").decode("utf-8"))
        if str(pkg_meta.get("version") or "") != expected_version:
            raise ValueError("更新包内版本号与目标发布版本不一致")
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("更新包元数据读取失败") from exc

    ordered = sorted(f for f in extracted_rel if f != "AI-Harness-Mesh.exe") + ["AI-Harness-Mesh.exe"]
    return ordered, file_hashes


def _safe_extract_release_zip(
    zip_path: Path,
    expected_version: str,
    dest_payload_dir: Path,
) -> Tuple[List[str], Dict[str, str]]:
    """Safely extract verified `ai-harness-mesh-<ver>-windows-x64.zip` and hash every file."""
    return _inspect_release_zip(zip_path, expected_version, dest_payload_dir=dest_payload_dir)


def _verify_release_proof_bundle(
    stage_parent: Path,
    expected_version: str,
    *,
    repo: str = DEFAULT_UPDATE_REPO,
    public_key_b64: str = TRUSTED_RELEASE_PUBLIC_KEY_B64,
) -> Tuple[List[str], Dict[str, str], str]:
    """Independently re-verify pinned Ed25519 signature, SHA256SUMS.txt, and ZIP inventory before swap (B2)."""
    if not stage_parent.is_dir() or _is_reparse_or_symlink(stage_parent):
        raise ValueError("更新暂存目录缺失或存在非法符号链接")
    stage_resolved = stage_parent.resolve()
    proof_dir = stage_resolved / "proof"
    if not proof_dir.is_dir() or _is_reparse_or_symlink(proof_dir) or not proof_dir.resolve().is_relative_to(stage_resolved):
        raise ValueError("缺少独立的发布签名证明目录，已拒绝切换，请重新下载更新")

    expected_zip_name = f"ai-harness-mesh-{expected_version}-windows-x64.zip"
    sums_path = proof_dir / "SHA256SUMS.txt"
    sig_path = proof_dir / "SHA256SUMS.txt.sig"
    zip_path = proof_dir / expected_zip_name
    for p in (sums_path, sig_path, zip_path):
        if not p.is_file() or _is_reparse_or_symlink(p) or not p.resolve().is_relative_to(proof_dir.resolve()):
            raise ValueError("发布签名证明文件不完整（缺少清单、签名或原始压缩包），已拒绝切换")

    if sums_path.stat().st_size > MAX_SUMS_BYTES or sig_path.stat().st_size > MAX_SIG_BYTES:
        raise ValueError("发布签名证明文件大小异常")
    sums_bytes = sums_path.read_bytes()
    sig_bytes = sig_path.read_bytes()
    if not verify_sha256sums_signature(sums_bytes, sig_bytes, public_key_b64=public_key_b64):
        raise ValueError("切换前 Ed25519 发布签名重验失败，已拒绝切换")

    sums_map = parse_sha256sums(sums_bytes, expected_repo=repo, expected_version=expected_version)
    expected_zip_sha = sums_map.get(expected_zip_name)
    if not expected_zip_sha:
        raise ValueError(f"已签名的 SHA256SUMS.txt 中缺少 {expected_zip_name}")
    if zip_path.stat().st_size > MAX_ARCHIVE_BYTES:
        raise ValueError("发布压缩包体积超过安全上限")
    actual_zip_sha = _file_sha256(zip_path)
    if not hmac.compare_digest(actual_zip_sha, expected_zip_sha.lower()):
        raise ValueError("发布压缩包 SHA-256 重验不匹配，已拒绝切换")

    files, file_hashes = _inspect_release_zip(zip_path, expected_version, dest_payload_dir=None)
    return files, file_hashes, actual_zip_sha


def stage_update_sync(
    *,
    state_dir: Optional[Path] = None,
    overrides: Optional[Dict[str, Any]] = None,
    current_version: str = APP_VERSION,
    downloader: Optional[Callable[[str, str, int, Optional[Callable[[int, int], None]]], bytes]] = None,
    public_key_b64: str = TRUSTED_RELEASE_PUBLIC_KEY_B64,
    allow_non_frozen: bool = False,
) -> Dict[str, Any]:
    """Download, verify Ed25519 signature + SHA-256, and stage the new release locally."""
    if not allow_non_frozen and not _can_hot_update_runtime():
        raise ValueError("当前为源码运行模式，请前往官方发布页下载或通过 git pull 更新")

    status = get_update_status(
        state_dir=state_dir,
        overrides=overrides,
        current_version=current_version,
        can_hot_update=True if allow_non_frozen else None,
    )
    if not status["update_available"] or not status["latest_version"]:
        raise ValueError("当前已是最新版本，暂无可下载更新")
    target_ver = status["latest_version"]
    expected_zip_name = f"ai-harness-mesh-{target_ver}-windows-x64.zip"
    if (
        not status["windows_zip_url"]
        or not status["sha256_url"]
        or not status["sig_url"]
        or status["windows_zip_name"] != expected_zip_name
    ):
        raise ValueError(
            "该版本缺少签名或完整发布文件（需同时包含 Windows 压缩包、SHA256SUMS.txt 与 SHA256SUMS.txt.sig），请前往发布页手动更新"
        )

    repo = status["repo"]
    dl_bytes_fn = downloader or _default_download_bytes

    upd_root = _updates_dir(state_dir)
    upd_root.mkdir(parents=True, exist_ok=True)
    if _is_reparse_or_symlink(upd_root):
        raise ValueError("更新暂存目录存在非法符号链接")

    tmp_zip = upd_root / f".dl-{target_ver}-{secrets.token_hex(6)}.zip"
    stage_parent = upd_root / f"stage-{target_ver}"
    payload_dir = stage_parent / "payload"
    if os.path.lexists(stage_parent) and _is_reparse_or_symlink(stage_parent):
        raise ValueError("更新暂存目录存在非法符号链接")

    try:
        _set_stage_progress(
            state="downloading",
            version=target_ver,
            percent=2,
            bytes_downloaded=0,
            bytes_total=0,
            message="正在下载校验清单与 Ed25519 签名…",
            error="",
        )
        sums_bytes = dl_bytes_fn(status["sha256_url"], repo, MAX_SUMS_BYTES, None)
        sig_bytes = dl_bytes_fn(status["sig_url"], repo, MAX_SIG_BYTES, None)

        _set_stage_progress(
            state="verifying",
            version=target_ver,
            percent=8,
            message="正在校验官方 Ed25519 发布签名…",
            error="",
        )
        if not verify_sha256sums_signature(sums_bytes, sig_bytes, public_key_b64=public_key_b64):
            raise ValueError("Ed25519 发布签名校验失败，已拒绝本次热更")

        sums_map = parse_sha256sums(sums_bytes, expected_repo=repo, expected_version=target_ver)
        expected_sha = sums_map.get(expected_zip_name)
        if not expected_sha:
            raise ValueError(f"已签名的 SHA256SUMS.txt 中未找到 {expected_zip_name}")

        def _on_prog(done: int, total: int) -> None:
            pct = 10 + int((done / total) * 75) if total > 0 else 45
            _set_stage_progress(
                state="downloading",
                version=target_ver,
                percent=min(85, pct),
                bytes_downloaded=done,
                bytes_total=total,
                message=f"正在下载 v{target_ver} 更新包…",
                error="",
            )

        _set_stage_progress(
            state="downloading",
            version=target_ver,
            percent=10,
            message=f"正在下载 v{target_ver} 更新包…",
            error="",
        )
        if downloader is None:
            actual_sha, zip_len = _default_download_to_file(
                status["windows_zip_url"], repo, tmp_zip, MAX_ARCHIVE_BYTES, _on_prog
            )
        else:
            zip_bytes = downloader(status["windows_zip_url"], repo, MAX_ARCHIVE_BYTES, _on_prog)
            zip_len = len(zip_bytes)
            actual_sha = hashlib.sha256(zip_bytes).hexdigest().lower()
            fd = os.open(tmp_zip, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(zip_bytes)

        _set_stage_progress(
            state="verifying",
            version=target_ver,
            percent=88,
            bytes_downloaded=zip_len,
            bytes_total=zip_len,
            message="正在核对更新包 SHA-256 哈希…",
            error="",
        )
        if not hmac.compare_digest(actual_sha, expected_sha.lower()):
            raise ValueError("更新包 SHA-256 哈希与签名清单不匹配，已中止更新")

        _set_stage_progress(
            state="verifying",
            version=target_ver,
            percent=94,
            message="正在解压并核验全部文件完整性…",
            error="",
        )
        files, file_hashes = _safe_extract_release_zip(tmp_zip, target_ver, payload_dir)
        exe_sha = file_hashes["AI-Harness-Mesh.exe"]

        # Persist original release proof bundle (SHA256SUMS.txt, .sig, and verified ZIP)
        # so apply_staged_update() can independently re-verify pinned signature & archive inventory.
        proof_dir = stage_parent / "proof"
        if os.path.lexists(proof_dir):
            if _is_reparse_or_symlink(proof_dir):
                raise ValueError("更新证明目录存在非法符号链接")
            shutil.rmtree(proof_dir)
        proof_dir.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            try:
                os.chmod(stage_parent, 0o700)
                os.chmod(proof_dir, 0o700)
            except OSError:
                pass
        for fname, raw_bytes in (("SHA256SUMS.txt", sums_bytes), ("SHA256SUMS.txt.sig", sig_bytes)):
            pf = proof_dir / fname
            fd = os.open(pf, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(raw_bytes)
        proof_zip = proof_dir / expected_zip_name
        os.replace(tmp_zip, proof_zip)
        if os.name != "nt":
            try:
                os.chmod(proof_zip, 0o600)
            except OSError:
                pass

        manifest = {
            "repo": repo,
            "version": target_ver,
            "zip_name": expected_zip_name,
            "zip_sha256": actual_sha,
            "zip_bytes": zip_len,
            "exe_sha256": exe_sha,
            "payload_dir": str(payload_dir.resolve()),
            "proof_dir": str(proof_dir.resolve()),
            "files": files,
            "file_hashes": file_hashes,
            "verified_at": time.time(),
            "signature_verified": True,
        }
        _save_json_atomic(_staged_manifest_path(state_dir), manifest)

        _set_stage_progress(
            state="ready",
            version=target_ver,
            percent=100,
            bytes_downloaded=zip_len,
            bytes_total=zip_len,
            message=f"v{target_ver} 已通过 Ed25519 签名与 SHA-256 校验，重启即可完成更新",
            error="",
        )
        return {
            "ok": True,
            "staged": manifest,
            "update_status": get_update_status(
                state_dir=state_dir,
                overrides=overrides,
                current_version=current_version,
                can_hot_update=True if allow_non_frozen else None,
                public_key_b64=public_key_b64,
            ),
        }
    except Exception as exc:
        if os.path.lexists(stage_parent) and not _is_reparse_or_symlink(stage_parent):
            shutil.rmtree(stage_parent, ignore_errors=True)
        _set_stage_progress(
            state="error",
            version=target_ver,
            percent=0,
            message="",
            error=str(exc),
        )
        raise
    finally:
        tmp_zip.unlink(missing_ok=True)


def start_stage_update_async(
    *,
    state_dir: Optional[Path] = None,
    overrides: Optional[Dict[str, Any]] = None,
    current_version: str = APP_VERSION,
    downloader: Optional[Callable[[str, str, int, Optional[Callable[[int, int], None]]], bytes]] = None,
    public_key_b64: str = TRUSTED_RELEASE_PUBLIC_KEY_B64,
    allow_non_frozen: bool = False,
) -> Dict[str, Any]:
    """Atomically reserve staging slot under brief lock, then inspect status and launch worker outside lock."""
    if not allow_non_frozen and not _can_hot_update_runtime():
        raise ValueError("当前为源码运行模式，请前往官方发布页下载或通过 git pull 更新")

    with _STAGE_LOCK:
        if _STAGE_PROGRESS["state"] in ("downloading", "verifying", "applying"):
            already_running = True
            prev_progress = None
        else:
            already_running = False
            prev_progress = dict(_STAGE_PROGRESS)
            _STAGE_PROGRESS.update(
                state="downloading",
                version="",
                percent=0,
                bytes_downloaded=0,
                bytes_total=0,
                message="正在检查可下载更新…",
                error="",
            )

    if already_running:
        return {
            "ok": True,
            "already_running": True,
            "update_status": get_update_status(
                state_dir=state_dir,
                overrides=overrides,
                current_version=current_version,
                can_hot_update=True if allow_non_frozen else None,
                public_key_b64=public_key_b64,
            ),
        }

    started = False
    try:
        # Read disk manifest/proof bundle OUTSIDE _STAGE_LOCK so get_update_status never self-deadlocks.
        status = get_update_status(
            state_dir=state_dir,
            overrides=overrides,
            current_version=current_version,
            can_hot_update=True if allow_non_frozen else None,
            public_key_b64=public_key_b64,
        )
        if not status["can_stage_now"]:
            raise ValueError(
                "该版本缺少签名或完整发布文件（需同时包含 Windows 压缩包、SHA256SUMS.txt 与 SHA256SUMS.txt.sig），请前往发布页手动更新"
            )
        with _STAGE_LOCK:
            _STAGE_PROGRESS.update(
                state="downloading",
                version=status["latest_version"],
                percent=1,
                bytes_downloaded=0,
                bytes_total=0,
                message="正在准备下载更新…",
                error="",
            )

        def _runner() -> None:
            try:
                stage_update_sync(
                    state_dir=state_dir,
                    overrides=overrides,
                    current_version=current_version,
                    downloader=downloader,
                    public_key_b64=public_key_b64,
                    allow_non_frozen=allow_non_frozen,
                )
            except Exception as exc:
                with _STAGE_LOCK:
                    if _STAGE_PROGRESS["state"] in ("downloading", "verifying"):
                        _STAGE_PROGRESS.update(
                            state="error",
                            percent=0,
                            message="",
                            error=str(exc) or "下载或校验失败",
                        )

        threading.Thread(target=_runner, name="mesh-update-stager", daemon=True).start()
        started = True
    finally:
        if not started and prev_progress is not None:
            with _STAGE_LOCK:
                _STAGE_PROGRESS.clear()
                _STAGE_PROGRESS.update(prev_progress)

    return {
        "ok": True,
        "started": True,
        "update_status": get_update_status(
            state_dir=state_dir,
            overrides=overrides,
            current_version=current_version,
            can_hot_update=True if allow_non_frozen else None,
            public_key_b64=public_key_b64,
        ),
    }


# ---------------------------------------------------------------------------
# Apply & Restart (Detached Windows Swap Helper with Full-File Verification
# and Automatic Rollback)
# ---------------------------------------------------------------------------
_WINDOWS_SWAP_PS1 = r"""param(
    [Parameter(Mandatory=$true)]
    [string]$PlanPath
)
$ErrorActionPreference = "Stop"

function Test-ReparsePoint([string]$p) {
    if (-not $p) { return $false }
    if (Test-Path -LiteralPath $p) {
        $attr = [System.IO.File]::GetAttributes($p)
        return (($attr -band [System.IO.FileAttributes]::ReparsePoint) -ne 0)
    }
    return $false
}

function Assert-NoReparse([string]$p, [string]$stopAt) {
    $cur = $p
    $stopFull = if ($stopAt) { [System.IO.Path]::GetFullPath($stopAt).TrimEnd("\") } else { "" }
    while ($cur) {
        if (Test-ReparsePoint $cur) {
            throw "Refusing to operate on symlink or junction: $cur"
        }
        $curFull = [System.IO.Path]::GetFullPath($cur).TrimEnd("\")
        if ($stopFull -and ($curFull -ieq $stopFull)) { break }
        $parent = Split-Path -Parent $cur
        if (-not $parent -or $parent -eq $cur) { break }
        $cur = $parent
    }
}

function Assert-SafeRelative([string]$rel) {
    if ([string]::IsNullOrWhiteSpace($rel)) { throw "Empty relative path" }
    if ($rel.StartsWith("/") -or $rel.StartsWith("\") -or $rel.Contains(":") -or $rel.Contains("\")) {
        throw "Illegal relative path: $rel"
    }
    foreach ($seg in ($rel -split "/")) {
        if ([string]::IsNullOrEmpty($seg) -or $seg -eq "." -or $seg -eq "..") {
            throw "Path traversal blocked: $rel"
        }
    }
}

function Assert-UnderRoot([string]$candidate, [string]$rootFull) {
    $full = [System.IO.Path]::GetFullPath($candidate)
    $prefix = $rootFull.TrimEnd("\") + "\"
    if (-not $full.StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "Path escapes root: $full"
    }
    return $full
}

function Get-Sha256Hex([string]$filePath) {
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        $fs = [System.IO.File]::OpenRead($filePath)
        try {
            $hash = $sha.ComputeHash($fs)
            return ([System.BitConverter]::ToString($hash)).Replace("-", "").ToLowerInvariant()
        } finally { $fs.Dispose() }
    } finally { $sha.Dispose() }
}

function Write-Log([string]$msg) {
    try {
        if (-not (Test-ReparsePoint $script:LogPath)) {
            $ts = (Get-Date).ToString("yyyy-MM-dd HH:mm:ss")
            Add-Content -Path $script:LogPath -Value "[$ts] $msg" -Encoding UTF8
        }
    } catch {}
}

function Clear-PyInstallerEnv {
    # Frozen PyInstaller --onefile children inherit _PYI_* / _MEIPASS* vars; if passed to
    # the relaunched binary, its bootloader thinks it is a stage-2 child and hangs/fails.
    Get-ChildItem Env: -ErrorAction SilentlyContinue | Where-Object {
        $_.Name -like "_PYI_*" -or $_.Name -eq "_MEIPASS" -or $_.Name -eq "_MEIPASS2"
    } | ForEach-Object {
        Remove-Item -Path ("Env:" + $_.Name) -ErrorAction SilentlyContinue
    }
}

$plan = Get-Content -Path $PlanPath -Raw -Encoding UTF8 | ConvertFrom-Json
$oldPid = [int]$plan.old_pid
$oldStartTicks = [int64]$plan.old_pid_start_ticks
$appRoot = [System.IO.Path]::GetFullPath([string]$plan.app_root).TrimEnd("\")
$payloadDir = [System.IO.Path]::GetFullPath([string]$plan.payload_dir).TrimEnd("\")
$backupDir = [System.IO.Path]::GetFullPath([string]$plan.backup_dir).TrimEnd("\")
$updatesRoot = [System.IO.Path]::GetFullPath([string]$plan.updates_root).TrimEnd("\")
$stagedManifest = [System.IO.Path]::GetFullPath([string]$plan.staged_manifest)
$exeName = [string]$plan.exe_name
$script:LogPath = [System.IO.Path]::GetFullPath([string]$plan.log_path)

try {
    if ($exeName -cne "AI-Harness-Mesh.exe") { throw "Unexpected target executable name" }
    Assert-NoReparse $appRoot $appRoot
    Assert-NoReparse $updatesRoot $updatesRoot
    Assert-NoReparse $payloadDir $updatesRoot
    Assert-NoReparse (Split-Path -Parent $script:LogPath) $updatesRoot
    $null = Assert-UnderRoot $payloadDir $updatesRoot
    $null = Assert-UnderRoot $backupDir $updatesRoot
    $null = Assert-UnderRoot $stagedManifest $updatesRoot
    if (-not $stagedManifest.EndsWith("\staged.json", [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "Unexpected staged manifest path"
    }

    Write-Log "Update swap started for version $($plan.target_version), waiting for PID $oldPid"

    # 1. Wait for current process to exit cleanly; abort if still alive after 30s
    $deadline = (Get-Date).AddSeconds(30)
    $stillRunning = $false
    while ((Get-Date) -lt $deadline) {
        $p = Get-Process -Id $oldPid -ErrorAction SilentlyContinue
        if (-not $p) { $stillRunning = $false; break }
        if ($oldStartTicks -gt 0) {
            try {
                if ($p.StartTime.ToUniversalTime().Ticks -ne $oldStartTicks) {
                    $stillRunning = $false
                    break
                }
            } catch {}
        }
        $stillRunning = $true
        Start-Sleep -Milliseconds 300
    }
    if ($stillRunning) {
        Write-Log "ABORT: old process $oldPid did not exit within timeout; leaving install untouched"
        exit 4
    }
    Start-Sleep -Milliseconds 400

    # Wait briefly until existing target EXE is unlocked (PyInstaller bootloader teardown)
    $dstExeCheck = Assert-UnderRoot (Join-Path $appRoot $exeName) $appRoot
    if (Test-Path -LiteralPath $dstExeCheck) {
        $unlockDeadline = (Get-Date).AddSeconds(15)
        $unlocked = $false
        while ((Get-Date) -lt $unlockDeadline) {
            try {
                $fsLock = [System.IO.File]::Open($dstExeCheck, [System.IO.FileMode]::Open, [System.IO.FileAccess]::ReadWrite, [System.IO.FileShare]::None)
                $fsLock.Dispose()
                $unlocked = $true
                break
            } catch {
                Start-Sleep -Milliseconds 250
            }
        }
        if (-not $unlocked) {
            throw "Target $exeName remained locked after exit timeout"
        }
    }

    # 2. Verify EVERY staged file's path containment, reparse state, and SHA-256 BEFORE modifying app_root
    $fileHashes = @{}
    foreach ($prop in $plan.file_hashes.PSObject.Properties) {
        $fileHashes[$prop.Name] = ([string]$prop.Value).ToLowerInvariant()
    }
    foreach ($rel in $plan.files) {
        Assert-SafeRelative ([string]$rel)
        $relWin = ([string]$rel).Replace("/", "\")
        $src = Assert-UnderRoot (Join-Path $payloadDir $relWin) $payloadDir
        $null = Assert-UnderRoot (Join-Path $appRoot $relWin) $appRoot
        $null = Assert-UnderRoot (Join-Path $backupDir $relWin) $backupDir
        if (-not (Test-Path -LiteralPath $src)) { throw "Staged file missing: $rel" }
        Assert-NoReparse $src $payloadDir
        $exp = $fileHashes[[string]$rel]
        if (-not $exp -or $exp.Length -ne 64) { throw "Missing expected hash for $rel" }
        $act = Get-Sha256Hex $src
        if ($act -ne $exp) { throw "Staged file SHA-256 mismatch for $rel" }
    }

    # 3. Backup existing files in app_root
    New-Item -ItemType Directory -Force -Path $backupDir | Out-Null
    Assert-NoReparse $backupDir $updatesRoot
    $backedUp = New-Object System.Collections.Generic.List[string]
    $newlyCreated = New-Object System.Collections.Generic.List[string]

    try {
        foreach ($rel in $plan.files) {
            $relWin = ([string]$rel).Replace("/", "\")
            $dst = Assert-UnderRoot (Join-Path $appRoot $relWin) $appRoot
            if (Test-Path -LiteralPath $dst) {
                Assert-NoReparse $dst $appRoot
                $bDst = Assert-UnderRoot (Join-Path $backupDir $relWin) $backupDir
                $bPar = Split-Path -Parent $bDst
                if ($bPar) { New-Item -ItemType Directory -Force -Path $bPar | Out-Null }
                Copy-Item -LiteralPath $dst -Destination $bDst -Force
                $backedUp.Add($relWin)
            }
        }

        # 4. Copy verified staged files (AI-Harness-Mesh.exe is ordered LAST)
        foreach ($rel in $plan.files) {
            $relWin = ([string]$rel).Replace("/", "\")
            $src = Assert-UnderRoot (Join-Path $payloadDir $relWin) $payloadDir
            $dst = Assert-UnderRoot (Join-Path $appRoot $relWin) $appRoot
            $existedBefore = Test-Path -LiteralPath $dst
            $dstPar = Split-Path -Parent $dst
            if ($dstPar) {
                New-Item -ItemType Directory -Force -Path $dstPar | Out-Null
                Assert-NoReparse $dstPar $appRoot
            }
            if ($existedBefore) { Assert-NoReparse $dst $appRoot }
            $copied = $false
            for ($i = 0; $i -lt 25; $i++) {
                try {
                    Copy-Item -LiteralPath $src -Destination $dst -Force
                    $copied = $true
                    break
                } catch {
                    Start-Sleep -Milliseconds 400
                }
            }
            if (-not $copied) { throw "Failed to copy $relWin after retries" }
            if (-not $existedBefore) { $newlyCreated.Add($relWin) }
        }

        # 5. Post-copy SHA-256 verification of EVERY destination file before relaunch
        foreach ($rel in $plan.files) {
            $relWin = ([string]$rel).Replace("/", "\")
            $dst = Assert-UnderRoot (Join-Path $appRoot $relWin) $appRoot
            Assert-NoReparse $dst $appRoot
            $exp = $fileHashes[[string]$rel]
            $act = Get-Sha256Hex $dst
            if ($act -ne $exp) { throw "Post-copy SHA-256 verification failed for $rel" }
        }

        Write-Log "All destination files verified; relaunching"
        $newExe = Assert-UnderRoot (Join-Path $appRoot $exeName) $appRoot
        if ([bool]$plan.relaunch) {
            Clear-PyInstallerEnv
            $launched = Start-Process -FilePath $newExe -WorkingDirectory $appRoot -PassThru
            if (-not $launched) { throw "Failed to relaunch $exeName" }
        }
        if (Test-Path -LiteralPath $stagedManifest) {
            Remove-Item -LiteralPath $stagedManifest -Force -ErrorAction SilentlyContinue
        }
        Write-Log "Swap & relaunch complete"
    } catch {
        Write-Log "ERROR during swap: $($_.Exception.Message) - rolling back"
        foreach ($relWin in $newlyCreated) {
            try {
                $dst = Assert-UnderRoot (Join-Path $appRoot $relWin) $appRoot
                if (Test-Path -LiteralPath $dst) { Remove-Item -LiteralPath $dst -Force -ErrorAction SilentlyContinue }
            } catch {}
        }
        foreach ($relWin in $backedUp) {
            $bSrc = Assert-UnderRoot (Join-Path $backupDir $relWin) $backupDir
            $dst = Assert-UnderRoot (Join-Path $appRoot $relWin) $appRoot
            for ($r = 0; $r -lt 8; $r++) {
                try {
                    if (Test-Path -LiteralPath $bSrc) {
                        Copy-Item -LiteralPath $bSrc -Destination $dst -Force
                    }
                    break
                } catch {
                    Start-Sleep -Milliseconds 350
                }
            }
        }
        Write-Log "Rollback finished"
        if ([bool]$plan.relaunch) {
            try {
                $oldExe = Assert-UnderRoot (Join-Path $appRoot $exeName) $appRoot
                if (Test-Path -LiteralPath $oldExe) {
                    Clear-PyInstallerEnv
                    $null = Start-Process -FilePath $oldExe -WorkingDirectory $appRoot -PassThru
                }
            } catch {}
        }
        exit 1
    }
} catch {
    Write-Log "ABORT: $($_.Exception.Message)"
    exit 1
} finally {
    if ([bool]$plan.cleanup_self) {
        Remove-Item -LiteralPath $PlanPath -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath $PSCommandPath -Force -ErrorAction SilentlyContinue
    }
}
"""


def _probe_dir_writable(target: Path) -> bool:
    probe = target / f".mesh_upd_probe_{secrets.token_hex(4)}"
    try:
        fd = os.open(probe, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("ok")
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        probe.unlink(missing_ok=True)
        return False


def _current_process_start_utc_ticks() -> int:
    if os.name != "nt":
        return 0
    try:
        import ctypes
        from ctypes import wintypes

        creation = wintypes.FILETIME()
        exit_t = wintypes.FILETIME()
        kernel_t = wintypes.FILETIME()
        user_t = wintypes.FILETIME()
        h = ctypes.windll.kernel32.GetCurrentProcess()
        if ctypes.windll.kernel32.GetProcessTimes(
            h, ctypes.byref(creation), ctypes.byref(exit_t), ctypes.byref(kernel_t), ctypes.byref(user_t)
        ):
            # Windows FILETIME is 100-ns intervals since 1601-01-01; .NET DateTime UTC Ticks is since 0001-01-01
            ft = (creation.dwHighDateTime << 32) | creation.dwLowDateTime
            return int(ft + 504911232000000000)
    except Exception:
        pass
    return 0


def apply_staged_update(
    *,
    state_dir: Optional[Path] = None,
    app_root: Optional[Path] = None,
    db_path: Optional[Path] = None,
    current_version: str = APP_VERSION,
    on_restart_requested: Optional[Callable[[], None]] = None,
    spawn_helper: bool = True,
    relaunch: bool = True,
    allow_non_frozen: bool = False,
    public_key_b64: str = TRUSTED_RELEASE_PUBLIC_KEY_B64,
) -> Dict[str, Any]:
    """Independently re-verify release proof bundle & every staged file, back up DB, spawn swap helper, and restart."""
    if not allow_non_frozen and not _can_hot_update_runtime():
        raise ValueError("当前为源码运行模式，不支持原地重启替换")

    eff_state = Path(state_dir) if state_dir is not None else STATE_DIR
    raw_root = Path(app_root) if app_root is not None else ROOT
    if _is_reparse_or_symlink(raw_root) or not raw_root.is_dir():
        raise ValueError("安装目录无效或包含符号链接")
    eff_root = raw_root.resolve()
    if not _probe_dir_writable(eff_root):
        raise ValueError("当前安装目录无写入权限，请手动下载压缩包覆盖或将程序移至可写目录")

    with _STAGE_LOCK:
        prev_state = dict(_STAGE_PROGRESS)
        if _STAGE_PROGRESS["state"] in ("downloading", "verifying", "applying"):
            raise ValueError("已有更新任务正在进行，请稍候完成")
        _STAGE_PROGRESS.update(state="applying", percent=100, error="")

    upd_dir = _updates_dir(eff_state)
    upd_dir.mkdir(parents=True, exist_ok=True)
    if _is_reparse_or_symlink(upd_dir):
        _set_stage_progress(**prev_state)
        raise ValueError("更新暂存目录存在非法符号链接")

    try:
        with local_process_lock(upd_dir / "update-apply.lock") as locked:
            if not locked:
                raise ValueError("另一个更新切换任务正在运行，请勿重复操作")

            manifest = _load_json_safe(_staged_manifest_path(eff_state))
            ver = str(manifest.get("version") or "").strip() if manifest else ""
            payload_dir_raw = str(manifest.get("payload_dir") or "").strip() if manifest else ""
            if not ver or not is_newer_version(ver, current_version) or not payload_dir_raw:
                raise ValueError("未找到已校验就绪的更新包，请先点击下载更新")
            repo = validate_repo_slug(str(manifest.get("repo") or DEFAULT_UPDATE_REPO).strip())
            payload_dir = Path(payload_dir_raw)
            _assert_no_reparse_ancestors(payload_dir, upd_dir.resolve())
            payload_dir = payload_dir.resolve()
            if not payload_dir.is_relative_to(upd_dir.resolve()) or payload_dir.parent == upd_dir.resolve():
                raise ValueError("更新暂存目录位置无效")

            # Re-verify pinned Ed25519 signature, SHA256SUMS.txt, and ZIP archive inventory independently of staged.json!
            files, file_hashes, _zip_sha = _verify_release_proof_bundle(
                payload_dir.parent,
                ver,
                repo=repo,
                public_key_b64=public_key_b64,
            )

            # Verify every expected file's hash on disk AND ensure no extra unexpected files exist in payload_dir
            expected_set = set(files)
            actual_disk_files = set()
            for p in payload_dir.rglob("*"):
                if _is_reparse_or_symlink(p):
                    raise ValueError("暂存目录中检测到非法符号链接，已中止更新")
                if p.is_file():
                    rel = p.relative_to(payload_dir).as_posix()
                    actual_disk_files.add(rel)
            if actual_disk_files != expected_set:
                raise ValueError("已暂存的更新文件清单发生变化，已中止更新，请重新下载")

            for rel in files:
                fpath = payload_dir / rel
                actual_h = _file_sha256(fpath)
                if not hmac.compare_digest(actual_h, str(file_hashes.get(rel) or "").lower()):
                    raise ValueError("已暂存的更新文件哈希发生变化，已中止更新，请重新下载")

            # Mandatory pre-update SQLite backup (fail closed if DB exists and backup fails!)
            backup_db_path = ""
            if db_path is not None and Path(db_path).is_file():
                import mesh_backup

                bdir = eff_state / "backups"
                bdir.mkdir(parents=True, exist_ok=True)
                bfile = bdir / f"pre-update-v{current_version}-{int(time.time())}-{secrets.token_hex(4)}.db"
                try:
                    mesh_backup.copy_database(Path(db_path), bfile)
                except Exception as exc:
                    raise RuntimeError(f"更新前自动备份本地数据库失败，已中止更新：{exc}") from exc
                backup_db_path = str(bfile)

            nonce = secrets.token_hex(6)
            ts = int(time.time())
            backup_dir = upd_dir / f"backup-v{current_version}-{ts}-{nonce}"
            plan_path = upd_dir / f"swap-plan-{nonce}.json"
            script_path = upd_dir / f"apply-update-{nonce}.ps1"
            log_path = upd_dir / "apply-update.log"

            # Guarantee AI-Harness-Mesh.exe is always copied LAST
            ordered_files = [f for f in files if f != "AI-Harness-Mesh.exe"] + ["AI-Harness-Mesh.exe"]

            plan = {
                "old_pid": os.getpid(),
                "old_pid_start_ticks": _current_process_start_utc_ticks(),
                "current_version": current_version,
                "target_version": ver,
                "app_root": str(eff_root),
                "updates_root": str(upd_dir.resolve()),
                "payload_dir": str(payload_dir),
                "backup_dir": str(backup_dir.resolve()),
                "staged_manifest": str(_staged_manifest_path(eff_state).resolve()),
                "exe_name": "AI-Harness-Mesh.exe",
                "exe_sha256": file_hashes["AI-Harness-Mesh.exe"],
                "files": ordered_files,
                "file_hashes": file_hashes,
                "log_path": str(log_path.resolve()),
                "relaunch": bool(relaunch),
                "cleanup_self": bool(spawn_helper),
            }
            _write_exclusive_text(plan_path, json.dumps(plan, ensure_ascii=False, indent=2))
            _write_exclusive_text(script_path, _WINDOWS_SWAP_PS1)

            if spawn_helper:
                ps_exe = system_exe("powershell.exe")
                if not ps_exe:
                    raise RuntimeError("未找到系统 PowerShell，无法执行自动替换")
                flags = 0
                if os.name == "nt":
                    # Avoid DETACHED_PROCESS and -WindowStyle Hidden on Windows 11 PowerShell 5.1,
                    # which silently skip or hang script execution; CREATE_NO_WINDOW hides the console cleanly.
                    flags = (
                        getattr(subprocess, "CREATE_NO_WINDOW", 0)
                        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                    )
                helper_env = {
                    k: v
                    for k, v in os.environ.items()
                    if not k.startswith("_PYI_") and k not in ("_MEIPASS", "_MEIPASS2")
                }
                subprocess.Popen(
                    [
                        ps_exe,
                        "-NoProfile",
                        "-NonInteractive",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-File",
                        str(script_path.resolve()),
                        "-PlanPath",
                        str(plan_path.resolve()),
                    ],
                    cwd=str(upd_dir.resolve()),
                    env=helper_env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=flags,
                    close_fds=True,
                )

            _set_stage_progress(
                state="applying",
                version=ver,
                percent=100,
                message=f"正在退出当前实例并切换至 v{ver}…",
                error="",
            )
            if on_restart_requested is not None:
                on_restart_requested()

            return {
                "ok": True,
                "restarting": True,
                "target_version": ver,
                "backup_db": backup_db_path,
                "plan_path": str(plan_path.resolve()),
                "script_path": str(script_path.resolve()),
            }
    except Exception:
        _set_stage_progress(**prev_state)
        raise
