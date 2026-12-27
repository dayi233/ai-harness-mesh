"""Cross-platform runtime discovery and configuration for AI Harness Mesh Bridge.

Automatically discovers Python, Node.js, OpenAI Codex CLI/Desktop, DeepSeek Harness (DSH),
and Google Antigravity across Windows, macOS, and Linux with zero machine-hardcoded paths.
User overrides are persisted in `<state_dir>/config.json` without ever storing credentials or tokens.
"""
from __future__ import annotations

import json
import os
import re
import hashlib
import hmac
import secrets
import shutil
import stat
import string
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.dont_write_bytecode = True


def _resolve_app_root() -> Path:
    if getattr(sys, "frozen", False):
        # Running as a compiled PyInstaller / standalone executable
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _resolve_state_dir(app_root: Path) -> Path:
    env_state = os.environ.get("AI_BRIDGE_STATE_DIR", "").strip()
    if env_state:
        target = Path(env_state).expanduser().resolve()
        target.mkdir(parents=True, exist_ok=True)
        return target
    # Store all runtime databases, local path overrides, and window profiles in the user's
    # home directory (`~/.ai-harness-bridge`) so the repository/app folder stays 100% clean
    # and never accumulates personal paths, chat logs, or config backups.
    user_state = Path.home() / ".ai-harness-bridge"
    user_state.mkdir(parents=True, exist_ok=True)
    return user_state.resolve()


ROOT = _resolve_app_root()
STATE_DIR = _resolve_state_dir(ROOT)
APP_VERSION = "2.0.1"
CODEX_MCP_NAME = "harness_bridge_v1"
CONFIG_FILE = STATE_DIR / "config.json"
DEFAULT_DB_PATH = STATE_DIR / "bridge.db"
DEFAULT_RECEIPTS_DIR = STATE_DIR / "receipts"

VALID_AGENTS = ("antigravity", "codex", "dsh", "user")
PEER_HARNESSES = ("antigravity", "codex", "dsh")
_DISCOVERY_CACHE: Dict[str, Optional[str]] = {}
_WORKSPACE_CACHE: Dict[Tuple[str, ...], Path] = {}


@contextmanager
def local_process_lock(path: Path):
    """Hold an OS lock for the lifetime of the context, including across blocking calls."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as stream:
        try:
            if os.name == "nt":
                import msvcrt
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        yield True


def _token_epochs_path(state_dir: Optional[Path] = None) -> Path:
    return (Path(state_dir) if state_dir is not None else STATE_DIR) / "token-epochs.json"


def _load_token_epochs(state_dir: Optional[Path] = None) -> Dict[str, int]:
    path = _token_epochs_path(state_dir)
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {str(k).strip().lower(): int(v) for k, v in raw.items() if isinstance(v, int) and v >= 0}
    except (OSError, ValueError, TypeError):
        pass
    return {}


def _save_token_epochs(epochs: Dict[str, int], *, state_dir: Optional[Path] = None) -> None:
    base = Path(state_dir) if state_dir is not None else STATE_DIR
    base.mkdir(parents=True, exist_ok=True)
    target = _token_epochs_path(base)
    candidate = target.with_name(f".token-epochs-{secrets.token_hex(6)}.tmp")
    fd = os.open(candidate, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(epochs, ensure_ascii=False, sort_keys=True) + "\n")
        os.replace(candidate, target)
    finally:
        candidate.unlink(missing_ok=True)


def mesh_agent_token(agent_id: str, *, state_dir: Optional[Path] = None) -> str:
    """Derive an agent-scoped credential from the local Mesh installation secret and epoch."""
    base = Path(state_dir) if state_dir is not None else STATE_DIR
    secret_path = base / "agent-auth.key"
    try:
        secret = secret_path.read_bytes()
    except FileNotFoundError:
        base.mkdir(parents=True, exist_ok=True)
        candidate = secret_path.with_name(f".agent-auth-{secrets.token_hex(8)}")
        fd = os.open(candidate, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(secrets.token_bytes(32))
            try:
                os.link(candidate, secret_path)
            except FileExistsError:
                pass
        finally:
            candidate.unlink(missing_ok=True)
        secret = secret_path.read_bytes()
    aid = agent_id.strip().lower()
    epoch = _load_token_epochs(base).get(aid, 0)
    msg = f"{aid}:v{epoch}".encode() if epoch > 0 else aid.encode()
    return hmac.new(secret, msg, hashlib.sha256).hexdigest()


def rotate_agent_token(agent_id: str, *, state_dir: Optional[Path] = None) -> int:
    """Rotate an agent's token epoch and remove any persisted token file (B3 revocation)."""
    aid = agent_id.strip().lower()
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", aid):
        raise ValueError("invalid agent_id")
    base = Path(state_dir) if state_dir is not None else STATE_DIR
    with local_process_lock(base / "token-epochs.lock"):
        epochs = _load_token_epochs(base)
        new_epoch = epochs.get(aid, 0) + 1
        epochs[aid] = new_epoch
        _save_token_epochs(epochs, state_dir=base)
    token_file = base / "tokens" / f"{aid}.token"
    try:
        token_file.unlink(missing_ok=True)
    except OSError:
        pass
    return new_epoch


def revoke_agent_token_file(agent_id: str, *, state_dir: Optional[Path] = None) -> int:
    """Alias for persistent credential revocation on final unbind."""
    return rotate_agent_token(agent_id, state_dir=state_dir)


def clear_ui_session_token(*, state_dir: Optional[Path] = None) -> None:
    target = (Path(state_dir) if state_dir is not None else STATE_DIR) / "ui-session.token"
    try:
        target.unlink(missing_ok=True)
    except OSError:
        pass


def mesh_agent_token_file(
    agent_id: str,
    *,
    state_dir: Optional[Path] = None,
    token: Optional[str] = None,
) -> Path:
    """Write an agent-scoped bearer token to a private 0600 file inside STATE_DIR."""
    aid = agent_id.strip().lower()
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", aid):
        raise ValueError("invalid agent_id")
    eff_token = str(token).strip() if token is not None else mesh_agent_token(aid)
    token_dir = (Path(state_dir) if state_dir is not None else STATE_DIR) / "tokens"
    token_dir.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        try:
            os.chmod(token_dir, 0o700)
        except OSError:
            pass
    target = token_dir / f"{aid}.token"
    if target.is_file():
        try:
            if target.read_text(encoding="utf-8").strip() == eff_token:
                return target
        except OSError:
            pass
    candidate = target.with_name(f".{aid}-{secrets.token_hex(6)}.tmp")
    fd = os.open(candidate, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(eff_token + "\n")
        os.replace(candidate, target)
    finally:
        candidate.unlink(missing_ok=True)
    return target


def write_ui_session_token(token: str, *, state_dir: Optional[Path] = None) -> Path:
    """Persist the local console bootstrap token in a private 0600 file inside STATE_DIR."""
    base = Path(state_dir) if state_dir is not None else STATE_DIR
    base.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        try:
            os.chmod(base, 0o700)
        except OSError:
            pass
    target = base / "ui-session.token"
    candidate = target.with_name(f".ui-session-{secrets.token_hex(6)}.tmp")
    fd = os.open(candidate, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(str(token).strip() + "\n")
        os.replace(candidate, target)
    finally:
        candidate.unlink(missing_ok=True)
    return target


def read_ui_session_token(*, state_dir: Optional[Path] = None) -> str:
    target = (Path(state_dir) if state_dir is not None else STATE_DIR) / "ui-session.token"
    try:
        return target.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def clear_discovery_cache() -> None:
    _DISCOVERY_CACHE.clear()
    _WORKSPACE_CACHE.clear()


def _cached_discover(key: str, fn: Any) -> Optional[str]:
    if key not in _DISCOVERY_CACHE:
        _DISCOVERY_CACHE[key] = fn()
    return _DISCOVERY_CACHE[key]


def is_frozen_binary() -> bool:
    return bool(getattr(sys, "frozen", False))


def safe_which(name: str) -> Optional[str]:
    """Locate an executable strictly from absolute directories in PATH (never implicit Windows CWD)."""
    if not isinstance(name, str) or not name.strip() or any(c in name for c in ("/", "\\", "\x00")):
        return None
    raw_path = os.environ.get("PATH", "")
    if not raw_path:
        return None
    if os.name == "nt":
        raw_exts = os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD")
        exts = [e.lower() for e in raw_exts.split(";") if e.strip().startswith(".")]
        if Path(name).suffix.lower() in exts:
            candidates = [name]
        else:
            candidates = [name + ext for ext in exts]
    else:
        candidates = [name]
    for entry in raw_path.split(os.pathsep):
        cleaned = entry.strip().strip('"')
        if not cleaned or cleaned in (".", ".."):
            continue
        if cleaned.startswith("\\\\") or cleaned.startswith("//"):
            continue
        d = Path(cleaned)
        if not d.is_absolute() or not d.is_dir():
            continue
        for cname in candidates:
            cand = d / cname
            try:
                if cand.is_file() and (os.name == "nt" or os.access(cand, os.X_OK)):
                    return str(cand.resolve())
            except OSError:
                continue
    return None


def get_self_invocation(submode: str, extra_args: Optional[List[str]] = None) -> List[str]:
    """Return command argv `[exe, ...]` to invoke `--mcp`, `--cli`, or `--agy-sidebar` portably."""
    args = list(extra_args or [])
    if is_frozen_binary():
        return [str(Path(sys.executable).resolve()), f"--{submode}", *args]
    script_map = {
        "mcp": "bridge_mcp.py",
        "cli": "bridge_cli.py",
        "agy-sidebar": "agy_sidebar_bridge.py",
        "gui": "bridge_gui.py",
    }
    script_path = str((ROOT / script_map[submode]).resolve())
    return [_discover_python(), "-X", "utf8", script_path, *args]


def _windows_drives() -> List[Path]:
    if os.name != "nt":
        return []
    drives: List[Path] = []
    for letter in string.ascii_uppercase:
        p = Path(f"{letter}:/")
        if p.exists():
            drives.append(p)
    return drives


def is_symlink_or_junction(path: Path) -> bool:
    """Return True if path is a symlink or Windows path-redirecting reparse point (Name Surrogate).

    Uses Microsoft's `IsReparseTagNameSurrogate` bit (`0x20000000`) on Windows `st_reparse_tag`
    so path-redirecting tags (`IO_REPARSE_TAG_SYMLINK`, `IO_REPARSE_TAG_MOUNT_POINT`, `IO_REPARSE_TAG_LX_SYMLINK`,
    etc.) are rejected while benign non-redirecting tags like OneDrive Files On-Demand (`0x9000*` /
    `0x80000021`) and NTFS dedup (`0x80000013`) keep working.
    """
    try:
        if path.is_symlink():
            return True
        if hasattr(path, "is_junction") and path.is_junction():
            return True
        st = os.lstat(path)
        if os.name == "nt":
            reparse_tag = getattr(st, "st_reparse_tag", 0)
            if reparse_tag:
                return bool(int(reparse_tag) & 0x20000000)
            return False
        return False
    except OSError:
        return False


def reject_reparse_ancestors(
    path: Path,
    *,
    depth: int = 3,
    message: str = "路径包含符号链接或目录联接，已拒绝操作",
) -> None:
    """Unified link/junction traversal check across config, backup, and diagnostic writers (C3)."""
    cur = path
    for _ in range(max(1, depth)):
        if os.name != "nt" and str(cur) in ("/var", "/tmp", "/etc"):
            break
        if is_symlink_or_junction(cur):
            raise ValueError(message)
        if cur.parent == cur:
            break
        cur = cur.parent


_BASE_CHILD_ENV_KEYS = frozenset(
    {
        "PATH",
        "HOME",
        "USER",
        "LOGNAME",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "LC_MESSAGES",
        "TZ",
        "TERM",
        "COLORTERM",
        "NO_COLOR",
        "FORCE_COLOR",
        "TMPDIR",
        "TEMP",
        "TMP",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "REQUESTS_CA_BUNDLE",
        "NODE_EXTRA_CA_CERTS",
        "PYTHONUTF8",
        "PYTHONIOENCODING",
        "PYTHONDONTWRITEBYTECODE",
        # Windows system essentials
        "SystemRoot",
        "WINDIR",
        "ComSpec",
        "PATHEXT",
        "OS",
        "PROCESSOR_ARCHITECTURE",
        "NUMBER_OF_PROCESSORS",
        "ProgramFiles",
        "ProgramFiles(x86)",
        "ProgramData",
        "CommonProgramFiles",
        "CommonProgramFiles(x86)",
        "LOCALAPPDATA",
        "APPDATA",
        "USERPROFILE",
        "HOMEDRIVE",
        "HOMEPATH",
        "SystemDrive",
    }
)

_PURPOSE_ENV_KEYS: Dict[str, frozenset[str]] = {
    "document": frozenset(),
    "tool": frozenset(
        {
            "NPM_CONFIG_PREFIX",
            "NPM_CONFIG_CACHE",
            "PNPM_HOME",
            "VOLTA_HOME",
            "NVM_HOME",
            "NVM_SYMLINK",
            "NODE_PATH",
            "PSModulePath",
        }
    ),
    "git": frozenset({"GIT_EXEC_PATH", "GIT_TEMPLATE_DIR"}),
    "test": frozenset(
        {
            "VIRTUAL_ENV",
            "CONDA_PREFIX",
            "CONDA_DEFAULT_ENV",
            "CONDA_EXE",
            "CONDA_SHLVL",
            "UV_CACHE_DIR",
            "PIP_CACHE_DIR",
            "NODE_PATH",
            "NPM_CONFIG_CACHE",
            "PNPM_HOME",
            "VOLTA_HOME",
            "NVM_HOME",
            "NVM_SYMLINK",
            "PW_MODULE",
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD",
            "PYTEST_ADDOPTS",
            "RUSTUP_HOME",
            "CARGO_HOME",
            "GOPATH",
            "GOMODCACHE",
            "GOCACHE",
            "DOTNET_ROOT",
            "JAVA_HOME",
            "MAVEN_OPTS",
            "GRADLE_USER_HOME",
            "CMAKE_PREFIX_PATH",
            "CC",
            "CXX",
            "XDG_CACHE_HOME",
            "XDG_CONFIG_HOME",
            "XDG_DATA_HOME",
        }
    ),
    "client": frozenset(
        {
            "XDG_CONFIG_HOME",
            "XDG_DATA_HOME",
            "XDG_STATE_HOME",
            "XDG_CACHE_HOME",
            "HTTP_PROXY",
            "HTTPS_PROXY",
            "NO_PROXY",
            "ALL_PROXY",
            "http_proxy",
            "https_proxy",
            "no_proxy",
            "all_proxy",
            # Mesh isolation & test-harness routing vars (never admin/UI tokens)
            "AI_BRIDGE_STATE_DIR",
            "AI_BRIDGE_DB",
            "AI_BRIDGE_WORKSPACE_DIR",
            "AI_BRIDGE_PYTHON",
            "AI_BRIDGE_DISABLE_UPDATE_CHECK",
            "AI_BRIDGE_HOP_DEPTH",
            "AI_BRIDGE_THREAD_ID",
            "AI_BRIDGE_AGENT",
        }
    ),
}

_CLIENT_ADAPTER_ENV_KEYS: Dict[str, frozenset[str]] = {
    "codex": frozenset(
        {
            "CODEX_HOME",
            "CODEX_API_KEY",
            "OPENAI_API_KEY",
            "OPENAI_BASE_URL",
            "OPENAI_ORG_ID",
            "OPENAI_PROJECT",
            "AZURE_OPENAI_API_KEY",
            "AZURE_OPENAI_ENDPOINT",
        }
    ),
    "dsh": frozenset({"DSH_HOME", "DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL"}),
    "ds-bot": frozenset({"DSH_HOME", "DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL"}),
    "claude-code": frozenset(
        {
            "CLAUDE_CONFIG_DIR",
            "CLAUDE_CODE_GIT_BASH_PATH",
            "ANTHROPIC_API_KEY",
            "ANTHROPIC_BASE_URL",
            "ANTHROPIC_AUTH_TOKEN",
            "ANTHROPIC_MODEL",
            "CLAUDE_CODE_USE_BEDROCK",
            "CLAUDE_CODE_USE_VERTEX",
            "AWS_REGION",
            "CLOUD_ML_REGION",
        }
    ),
    "opencode": frozenset(
        {
            "OPENCODE_CONFIG",
            "OPENCODE_CONFIG_DIR",
            "OPENCODE_CONFIG_CONTENT",
            "OPENAI_API_KEY",
            "OPENAI_BASE_URL",
            "ANTHROPIC_API_KEY",
            "ANTHROPIC_BASE_URL",
            "DEEPSEEK_API_KEY",
            "DEEPSEEK_BASE_URL",
            "GEMINI_API_KEY",
            "OPENROUTER_API_KEY",
        }
    ),
    "gemini-cli": frozenset(
        {
            "GEMINI_CLI_HOME",
            "GEMINI_API_KEY",
            "GOOGLE_API_KEY",
            "GOOGLE_CLOUD_PROJECT",
            "GOOGLE_GENAI_USE_VERTEXAI",
        }
    ),
    "qwen-code": frozenset({"QWEN_API_KEY", "DASHSCOPE_API_KEY", "OPENAI_API_KEY", "OPENAI_BASE_URL"}),
    "kimi-code": frozenset({"KIMI_CODE_HOME", "KIMI_API_KEY", "MOONSHOT_API_KEY", "OPENAI_API_KEY", "OPENAI_BASE_URL"}),
    "minimax-code": frozenset({"MINIMAX_DATA_DIR", "MINIMAX_API_KEY", "ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL"}),
    "codebuddy": frozenset({"CODEBUDDY_API_KEY", "DEEPSEEK_API_KEY"}),
    "cursor": frozenset({"CURSOR_API_KEY"}),
    "antigravity": frozenset(
        {
            "ANTIGRAVITY_LS_ADDRESS",
            "ANTIGRAVITY_CSRF_TOKEN",
            "ANTIGRAVITY_AGENTAPI_EXE",
            "ANTIGRAVITY_BRAIN_DIR",
            "ANTIGRAVITY_DIR",
        }
    ),
}


def build_minimal_child_env(
    purpose: str,
    *,
    agent_id: str = "",
    extra: Optional[Dict[str, str]] = None,
) -> Dict[str, str]:
    """Build a minimal allowlisted environment for child processes by purpose (B4).

    Only explicitly allowlisted OS/system paths and adapter-scoped variables are inherited;
    unrelated cloud, repository, or Mesh UI credentials never leak into git, tests, or peers.
    """
    allowed: set[str] = set(_BASE_CHILD_ENV_KEYS) | set(_PURPOSE_ENV_KEYS.get(purpose, ()))
    aid = (agent_id or "").strip().lower()
    if purpose == "client" and aid:
        allowed |= _CLIENT_ADAPTER_ENV_KEYS.get(aid, frozenset())

    if os.name == "nt":
        allowed_lower = {k.lower() for k in allowed}
        env = {k: v for k, v in os.environ.items() if k.lower() in allowed_lower}
    else:
        env = {k: v for k, v in os.environ.items() if k in allowed}

    # Never carry internal Mesh admin/UI tokens or nested-session markers unless explicitly requested
    for forbidden in (
        "AI_BRIDGE_UI_TOKEN",
        "AI_BRIDGE_BROWSER_TOKEN",
        "AI_BRIDGE_ADMIN_TOKEN",
        "CLAUDECODE",
        "CLAUDE_CODE_ENTRYPOINT",
    ):
        env.pop(forbidden, None)
    if not (purpose == "client" and aid == "antigravity"):
        env.pop("ANTIGRAVITY_CSRF_TOKEN", None)
    env.pop("_MEIPASS2", None)

    env.setdefault("PYTHONUTF8", "1")
    if extra:
        env.update(extra)
    return env


def system_exe(name: str) -> Optional[str]:
    """Locate a Windows OS system binary strictly under %SystemRoot% (never CWD or untrusted PATH)."""
    low = (name or "").strip().lower()
    if os.name == "nt":
        sysroot = Path(os.environ.get("SystemRoot") or r"C:\Windows")
        if low in ("taskkill", "taskkill.exe"):
            cand = sysroot / "System32" / "taskkill.exe"
            return str(cand) if cand.is_file() else None
        if low in ("powershell", "powershell.exe"):
            cand = sysroot / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
            return str(cand) if cand.is_file() else None
        if low in ("cmd", "cmd.exe"):
            cand = sysroot / "System32" / "cmd.exe"
            return str(cand) if cand.is_file() else None
    return safe_which(name)


def _discover_python() -> str:
    env_py = os.environ.get("AI_BRIDGE_PYTHON", "").strip()
    if env_py and Path(env_py).is_file():
        return str(Path(env_py).resolve())

    if not is_frozen_binary() and sys.executable and Path(sys.executable).is_file():
        # Note: On Windows pythonw.exe has no stdout for stdio MCP; prefer sibling python.exe when present
        exe_path = Path(sys.executable).resolve()
        if exe_path.name.lower() == "pythonw.exe":
            console_py = exe_path.with_name("python.exe")
            if console_py.is_file():
                return str(console_py)
        return str(exe_path)

    for cmd_name in ("python3", "python"):
        found = safe_which(cmd_name)
        if found and Path(found).is_file() and "WindowsApps" not in str(found):
            return str(Path(found).resolve())

    if os.name == "nt":
        local_programs = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Python"
        if local_programs.is_dir():
            matches = sorted(local_programs.glob("Python3*/python.exe"), reverse=True)
            if matches:
                return str(matches[0].resolve())

    return sys.executable or "python"


def _discover_node() -> Optional[str]:
    env_node = os.environ.get("NODE_EXE", "").strip()
    if env_node and Path(env_node).is_file():
        return str(Path(env_node).resolve())

    found = safe_which("node")
    if found and Path(found).is_file():
        return str(Path(found).resolve())

    candidates: List[Path] = []
    home = Path.home()
    if os.name == "nt":
        pf = os.environ.get("ProgramFiles", "C:/Program Files")
        pfx86 = os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)")
        local_app = os.environ.get("LOCALAPPDATA", "")
        appdata = os.environ.get("APPDATA", "")
        candidates.extend(
            [
                Path(pf) / "nodejs" / "node.exe",
                Path(pfx86) / "nodejs" / "node.exe",
                Path(local_app) / "Programs" / "nodejs" / "node.exe",
                home / ".volta" / "bin" / "node.exe",
            ]
        )
        if appdata and (Path(appdata) / "nvm").is_dir():
            candidates.extend(sorted((Path(appdata) / "nvm").glob("v*/node.exe"), reverse=True))
        for drv in _windows_drives():
            try:
                candidates.extend(sorted(drv.glob("nodejs*/node.exe"), reverse=True))
            except OSError:
                pass
    else:
        candidates.extend(
            [
                Path("/opt/homebrew/bin/node"),
                Path("/usr/local/bin/node"),
                Path("/usr/bin/node"),
                home / ".volta" / "bin" / "node",
                home / ".local" / "share" / "fnm" / "aliases" / "default" / "bin" / "node",
            ]
        )
        nvm_dir = home / ".nvm" / "versions" / "node"
        if nvm_dir.is_dir():
            candidates.extend(sorted(nvm_dir.glob("v*/bin/node"), reverse=True))

    for c in candidates:
        try:
            if c.is_file():
                return str(c.resolve())
        except OSError:
            continue
    return None


def _extract_js_target_from_shim(shim_path: Path) -> Optional[str]:
    try:
        txt = shim_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    for m in re.finditer(r'([A-Za-z]:[\\/][^"\'\r\n]+?bin\.js|/[^"\'\s]+?bin\.js)', txt):
        cand = Path(m.group(1))
        if cand.is_file():
            return str(cand.resolve())
    return None


def _discover_dsh_entry() -> Optional[str]:
    env_entry = os.environ.get("DSH_ENTRY", "").strip()
    if env_entry and Path(env_entry).is_file():
        return str(Path(env_entry).resolve())

    home = Path.home()
    dsh_home = Path(os.environ.get("DSH_HOME", str(home / ".dsh")))
    candidates: List[Path] = [
        dsh_home / "profiles" / "node_modules" / "@deepseek-ai" / "dsh" / "lib" / "bin.js",
        home / "DeepSeek-Harness" / "apps" / "cli" / "lib" / "bin.js",
        home / "DeepSeek-Harness" / "node_modules" / "@deepseek-ai" / "dsh" / "lib" / "bin.js",
    ]

    # Check PATH / local bin shims (`dsh` / `dsh.cmd`)
    which_dsh = safe_which("dsh")
    if which_dsh:
        extracted = _extract_js_target_from_shim(Path(which_dsh))
        if extracted:
            return extracted
    for shim in (home / ".local" / "bin" / "dsh.cmd", home / ".local" / "bin" / "dsh"):
        if shim.is_file():
            extracted = _extract_js_target_from_shim(shim)
            if extracted:
                return extracted

    # Check global npm node_modules if npm is on PATH
    npm_cmd = safe_which("npm")
    if npm_cmd:
        try:
            no_win = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
            r = subprocess.run(
                [npm_cmd, "root", "-g"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=no_win,
                timeout=5,
                env=build_minimal_child_env("tool"),
            )
            if r.returncode == 0 and r.stdout.strip():
                candidates.append(Path(r.stdout.strip()) / "@deepseek-ai" / "dsh" / "lib" / "bin.js")
        except Exception:
            pass

    if os.name == "nt":
        appdata = os.environ.get("APPDATA", "")
        if appdata:
            candidates.append(Path(appdata) / "npm" / "node_modules" / "@deepseek-ai" / "dsh" / "lib" / "bin.js")
        for drv in _windows_drives():
            candidates.append(drv / "DeepSeek-Harness" / "apps" / "cli" / "lib" / "bin.js")
            candidates.append(drv / "DeepSeek-Harness" / "node_modules" / "@deepseek-ai" / "dsh" / "lib" / "bin.js")

    for c in candidates:
        try:
            if c.is_file():
                return str(c.resolve())
        except OSError:
            continue
    return None


def _resolve_npm_codex_vendor_exe(npm_bin_dir: Path) -> Optional[str]:
    """Resolve native `codex.exe` inside `@openai/codex` npm installation to avoid `.cmd` quote mangling."""
    nm = npm_bin_dir / "node_modules" / "@openai"
    if not nm.is_dir():
        return None
    for pat in ("codex*/vendor/*/codex/codex.exe", "codex/bin/codex.exe"):
        matches = sorted(nm.glob(pat), reverse=True)
        for m in matches:
            if m.is_file():
                return str(m.resolve())
    return None


def _discover_codex_exe() -> Optional[str]:
    env_codex = os.environ.get("CODEX_EXE", "").strip()
    if env_codex and Path(env_codex).is_file():
        return str(Path(env_codex).resolve())

    if os.name == "nt":
        # 1. Prefer native Windows `.exe` (MSIX Codex Desktop or native binary on PATH) over `.cmd` batch shims
        found = safe_which("codex.exe")
        if found and Path(found).is_file():
            return str(Path(found).resolve())

        win_apps = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "WindowsApps"
        try:
            matches = sorted(
                win_apps.glob("OpenAI.Codex_*/app/resources/codex.exe"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            if matches:
                return str(matches[0].resolve())
        except OSError:
            pass

        # Fallback via PowerShell Get-AppxPackage (WindowsApps blocks root directory listing for standard users)
        try:
            ps_exe = system_exe("powershell.exe")
            if not ps_exe:
                raise FileNotFoundError("powershell.exe")
            no_win = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            r = subprocess.run(
                [
                    ps_exe,
                    "-NoProfile",
                    "-Command",
                    "(Get-AppxPackage -Name 'OpenAI.Codex' | Sort-Object Version -Descending | Select-Object -First 1).InstallLocation",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=no_win,
                timeout=8,
                env=build_minimal_child_env("tool"),
            )
            loc = r.stdout.strip()
            if loc:
                candidate = Path(loc) / "app" / "resources" / "codex.exe"
                if candidate.is_file():
                    return str(candidate)
        except Exception:
            pass

        # 2. Check npm `@openai/codex` native vendor binary first, then `.cmd` shim
        appdata = os.environ.get("APPDATA", "")
        if appdata:
            npm_dir = Path(appdata) / "npm"
            vendor_exe = _resolve_npm_codex_vendor_exe(npm_dir)
            if vendor_exe:
                return vendor_exe
            npm_codex = npm_dir / "codex.cmd"
            if npm_codex.is_file():
                return str(npm_codex.resolve())

        found_any = safe_which("codex")
        if found_any:
            p = Path(found_any)
            if p.suffix.lower() in (".exe", ".cmd", ".bat") and p.is_file():
                if p.suffix.lower() == ".cmd":
                    v_exe = _resolve_npm_codex_vendor_exe(p.parent)
                    if v_exe:
                        return v_exe
                return str(p.resolve())
            if p.with_suffix(".cmd").is_file():
                return str(p.with_suffix(".cmd").resolve())
    else:
        found = safe_which("codex")
        if found and Path(found).is_file():
            return str(Path(found).resolve())
        for mac_linux_cand in (
            Path("/Applications/Codex.app/Contents/Resources/codex"),
            Path("/Applications/ChatGPT.app/Contents/Resources/codex"),
            Path("/opt/homebrew/bin/codex"),
            Path("/usr/local/bin/codex"),
            Path.home() / ".local" / "bin" / "codex",
        ):
            if mac_linux_cand.is_file():
                return str(mac_linux_cand.resolve())

    return None


def discover_dsh_profiles(dsh_home: Optional[Path] = None) -> List[Path]:
    """Return all initialized DSH profile directories (`desktop`, `web`, `headless`, `tui`, custom)."""
    home = Path(dsh_home) if dsh_home is not None else Path(get_config()["dsh_home"])
    profiles_root = home / "profiles"
    if not profiles_root.is_dir():
        return []
    skip_names = {"node_modules", ".pnpm"}
    priority = {"desktop": 0, "web": 1, "tui": 2, "headless": 3}
    found: List[Path] = []
    try:
        for child in profiles_root.iterdir():
            if not child.is_dir() or child.name.startswith(".") or child.name in skip_names:
                continue
            if (child / "package.json").is_file() or (child / "cordis.patch.yml").is_file():
                found.append(child)
    except OSError:
        return []
    found.sort(key=lambda p: (priority.get(p.name, 10), p.name))
    return found


def is_dsh_ui_profile(profile_dir: Path) -> bool:
    """Return True if a DSH profile is a long-lived interactive surface (`desktop`, `web`, etc.)."""
    if profile_dir.name == "headless":
        return False
    if profile_dir.name in ("desktop", "web"):
        return True
    manifest_file = profile_dir / "package.json"
    if manifest_file.is_file():
        try:
            manifest = json.loads(manifest_file.read_text(encoding="utf-8", errors="ignore"))
            bundles = ((manifest.get("dsh") or {}).get("profile") or {}).get("bundles") or []
            if any("web" in str(b) or "desktop" in str(b) for b in bundles):
                return True
        except Exception:
            pass
    return profile_dir.name != "headless"


def load_overrides() -> Dict[str, Any]:
    if CONFIG_FILE.is_file():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8-sig"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}
    return {}


def agent_auto_sync_enabled(agent_id: str, overrides: Optional[Dict[str, Any]] = None) -> bool:
    configured = load_overrides() if overrides is None else overrides
    if agent_id in ("opencode", "minimax-code", "qwen-code", "kimi-code", "gemini-cli", "codebuddy", "cursor"):
        return configured.get(f"auto_sync_{agent_id}") is True
    return configured.get(f"auto_sync_{agent_id}") is not False


def save_agent_auto_sync(agent_id: str, enabled: bool) -> None:
    save_overrides({f"auto_sync_{agent_id}": enabled})


def agy_model_id(value):
    import re
    if value is None or value == "":
        return ""
    if not isinstance(value,str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}",value):
        raise ValueError("请输入客户端支持的模型 ID")
    return value


def agy_dispatch_enabled():
    flag = os.environ.get("AI_BRIDGE_ANTIGRAVITY_AUTODISPATCH")
    return flag == "1" if flag is not None else load_overrides().get("agy_autodispatch") is True


def save_overrides(data: Dict[str, Any]) -> Dict[str, Any]:
    with local_process_lock(STATE_DIR / "config-write.lock") as locked:
        if not locked:
            raise RuntimeError("正在更新 Mesh 设置，请稍后重试")
        current = load_overrides()
        for k, v in data.items():
            if v is None or (isinstance(v, str) and not v.strip()):
                current.pop(k, None)
            else:
                current[k] = v.strip() if isinstance(v, str) else v
        tmp = CONFIG_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, CONFIG_FILE)
    # Listener, desktop, and update preference toggles cannot change executable locations.
    # Re-scanning WindowsApps on every such click can stall the HTTP response.
    if any(
        k != "codex_open_completed"
        and not k.startswith("auto_sync_")
        and not k.startswith("update_")
        for k in data
    ):
        clear_discovery_cache()
    return current


def _os_documents_candidates() -> List[Path]:
    out: List[Path] = []
    if os.name == "nt":
        try:
            import winreg  # type: ignore

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
            ) as k:
                val, _ = winreg.QueryValueEx(k, "Personal")
                if isinstance(val, str) and val.strip():
                    out.append(Path(os.path.expandvars(val.strip())))
        except Exception:
            pass
    out.append(Path.home() / "Documents")
    if os.name != "nt" and sys.platform != "darwin":
        xdg_dirs = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "user-dirs.dirs"
        if xdg_dirs.is_file():
            try:
                for line in xdg_dirs.read_text(encoding="utf-8", errors="ignore").splitlines():
                    m = re.match(r'^\s*XDG_DOCUMENTS_DIR\s*=\s*"([^"]+)"', line)
                    if m:
                        raw_dir = m.group(1).replace("$HOME", str(Path.home()))
                        out.insert(0, Path(os.path.expandvars(raw_dir)))
                        break
            except OSError:
                pass
    return out


def _probe_writable_dir(target: Path) -> bool:
    try:
        target.mkdir(parents=True, exist_ok=True)
        probe = target / f".mesh_write_probe_{os.getpid()}"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def resolve_safe_workspace_dir(*subparts: str) -> Path:
    """Resolve a guaranteed-writable workspace directory across any OS/account configuration.

    Prevents `[WinError 5] Access is denied` when `C:\\Users\\Administrator\\Documents` is a broken
    junction, redirected to another drive, or protected by Windows Defender Controlled Folder Access,
    falling back seamlessly to `~/.ai-harness-bridge/workspaces/...`.
    """
    key = tuple(subparts)
    cached = _WORKSPACE_CACHE.get(key)
    if cached is not None and cached.is_dir():
        return cached

    env_ws = (os.environ.get("AI_BRIDGE_WORKSPACE_DIR") or load_overrides().get("workspace_dir") or "").strip()
    candidates: List[Path] = []
    if env_ws:
        candidates.append(Path(env_ws).expanduser().joinpath(*subparts))
    for doc_base in _os_documents_candidates():
        candidates.append(doc_base.joinpath(*subparts))
    candidates.append(STATE_DIR.joinpath("workspaces", *subparts))

    for cand in candidates:
        if _probe_writable_dir(cand):
            resolved = cand.resolve()
            _WORKSPACE_CACHE[key] = resolved
            return resolved

    fallback = (STATE_DIR / "workspaces").joinpath(*subparts)
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback.resolve()


def validate_loopback_console_url(url: str) -> str:
    """Ensure plugin/mount consoleUrl is strictly local HTTP loopback to prevent Bearer token exfiltration."""
    from urllib.parse import urlparse

    raw = str(url or "").strip()
    parsed = urlparse(raw)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "http" or host not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("控制台地址必须是本机回环 HTTP 地址（127.0.0.1 / localhost / [::1]）")
    if parsed.username or parsed.password:
        raise ValueError("控制台地址不得包含认证信息")
    if parsed.port is not None and not (1 <= parsed.port <= 65535):
        raise ValueError("控制台端口超出有效范围")
    return raw


def _safe_resolved_path(raw_value: Any, fallback: Path) -> str:
    if isinstance(raw_value, str) and raw_value.strip() and not any(ord(c) < 32 for c in raw_value):
        cleaned = raw_value.strip()
        if not cleaned.startswith("\\\\") and not cleaned.startswith("//"):
            try:
                p = Path(cleaned).expanduser()
                if p.is_absolute() and ".." not in p.parts:
                    return str(p.resolve())
            except (OSError, ValueError):
                pass
    return str(fallback.expanduser().resolve())


def _safe_override_exe(raw_value: Any, fallback: Optional[str]) -> Optional[str]:
    if isinstance(raw_value, str) and raw_value.strip() and not any(ord(c) < 32 for c in raw_value):
        cleaned = raw_value.strip()
        if not cleaned.startswith("\\\\") and not cleaned.startswith("//"):
            try:
                p = Path(cleaned).expanduser()
                if p.is_absolute() and ".." not in p.parts and not p.is_symlink():
                    return str(p.resolve())
            except (OSError, ValueError):
                pass
    return fallback


def get_config() -> Dict[str, Any]:
    overrides = load_overrides()
    dsh_home = overrides.get("dsh_home") or os.environ.get("DSH_HOME") or str(Path.home() / ".dsh")
    codex_home = overrides.get("codex_home") or os.environ.get("CODEX_HOME") or str(Path.home() / ".codex")
    agy_config = overrides.get("agy_config_dir") or os.environ.get("AGY_CONFIG_DIR") or str(Path.home() / ".gemini" / "config")
    db_path = os.environ.get("AI_BRIDGE_DB") or overrides.get("db_path") or str(DEFAULT_DB_PATH)
    receipts_dir = overrides.get("receipts_dir") or str(DEFAULT_RECEIPTS_DIR)
    host = overrides.get("host") or os.environ.get("AI_BRIDGE_HOST") or "127.0.0.1"
    port = int(overrides.get("port") or os.environ.get("AI_BRIDGE_PORT") or 8765)

    return {
        "bridge_root": str(ROOT),
        "state_dir": str(STATE_DIR),
        "config_file": str(CONFIG_FILE),
        "db_path": _safe_resolved_path(db_path, DEFAULT_DB_PATH),
        "receipts_dir": _safe_resolved_path(receipts_dir, DEFAULT_RECEIPTS_DIR),
        "host": host,
        "port": port,
        "console_url": f"http://{host}:{port}",
        "python_exe": _safe_override_exe(overrides.get("python_exe"), None) or _cached_discover("python_exe", _discover_python) or "python",
        "node_exe": _safe_override_exe(overrides.get("node_exe"), None) or _cached_discover("node_exe", _discover_node),
        "dsh_entry": _safe_override_exe(overrides.get("dsh_entry"), None) or _cached_discover("dsh_entry", _discover_dsh_entry),
        "dsh_home": _safe_resolved_path(dsh_home, Path.home() / ".dsh"),
        "codex_exe": _safe_override_exe(overrides.get("codex_exe"), None) or _cached_discover("codex_exe", _discover_codex_exe),
        "codex_home": _safe_resolved_path(codex_home, Path.home() / ".codex"),
        "codex_open_completed": overrides.get("codex_open_completed") is True,
        "agy_config_dir": _safe_resolved_path(agy_config, Path.home() / ".gemini" / "config"),
        "max_hops": int(overrides.get("max_hops", 3)),
        "max_payload_chars": int(overrides.get("max_payload_chars", 200_000)),
        "default_timeout_sec": int(overrides.get("default_timeout_sec", 600)),
        "overrides": overrides,
    }
