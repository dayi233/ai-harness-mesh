"""OpenCode user model, per-dispatch variant and read-only CLI support."""
import hashlib
import json
import os
from functools import lru_cache
from pathlib import Path
import re
import subprocess

from bridge_config import STATE_DIR, build_minimal_child_env, local_process_lock
import mesh_jsonc


def _safe_xdg_root() -> Path:
    raw = (os.environ.get("XDG_CONFIG_HOME") or "").strip()
    if raw:
        if any(ord(c) < 32 for c in raw) or raw.startswith("\\\\") or raw.startswith("//"):
            raise ValueError("XDG_CONFIG_HOME 必须是本机绝对路径，不能为网络路径")
        p = Path(raw).expanduser()
        if not p.is_absolute() or ".." in p.parts:
            raise ValueError("XDG_CONFIG_HOME 必须是本机绝对路径，不能包含相对或越界段")
        return p
    return Path.home() / ".config"


def config_path():
    path = _safe_xdg_root() / "opencode/opencode.json"
    other = path.with_suffix(".jsonc")
    return other if other.exists() else path


def external_config():
    return any(os.environ.get(k) for k in ("OPENCODE_CONFIG", "OPENCODE_CONFIG_CONTENT", "OPENCODE_CONFIG_DIR"))


def require_standard_path(path):
    if external_config():
        raise ValueError("OpenCode 使用自定义配置，未改写用户默认值")
    if path.with_suffix(".jsonc").exists() and path.with_suffix(".json").exists():
        raise ValueError("OpenCode 同时存在 JSON 和 JSONC，合并配置后再试")


@lru_cache(maxsize=8)
def _major(exe, modified):
    result = subprocess.run([exe, "--version"], capture_output=True, stdin=subprocess.DEVNULL,
                            timeout=4, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                            env=build_minimal_child_env("client", agent_id="opencode"))
    match = re.fullmatch(rb"(?:opencode\s+)?v?([12])\.\d+\.\d+(?:[-+]\S+)?", result.stdout.strip())
    if result.returncode == 0 and match:
        return int(match[1])


def major(exe):
    if not exe or (os.name == "nt" and not str(exe).lower().endswith(".exe")):
        return None
    try:
        return _major(str(exe), Path(exe).stat().st_mtime_ns)
    except (OSError, subprocess.SubprocessError):
        return None


def mcp_key(path, version):
    if version:
        return "mcp.servers" if version == 2 else "mcp"
    try:
        data = mesh_jsonc.parse(mesh_jsonc.read_bytes(path))
        if "providers" in data or isinstance((data.get("mcp") or {}).get("servers"), dict):
            return "mcp.servers"
    except (OSError, ValueError, AttributeError):
        pass
    return "mcp"


def _levels(row):
    variants = row.get("variants")
    if isinstance(variants, dict):
        variants = [dict(v, id=k) for k, v in variants.items() if isinstance(v, dict)]
    if not isinstance(variants, list):
        return []
    return list(dict.fromkeys(v["id"] for v in variants if isinstance(v, dict)
                              and not v.get("disabled") and isinstance(v.get("id"), str)
                              and re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9._-]{0,79}", v["id"])))


def _variant_file(path, model):
    key = hashlib.sha256((str(path.resolve()) + "\n" + model).encode()).hexdigest()
    return STATE_DIR / "opencode" / (key + ".json")


def _read(path):
    require_standard_path(path)
    if not path.is_file():
        raise ValueError("未找到可用的 OpenCode 用户 JSON 配置")
    raw = mesh_jsonc.read_bytes(path)
    data = mesh_jsonc.parse(raw)
    if not isinstance(data.get("model", ""), str):
        raise ValueError("无法识别 OpenCode 用户配置")
    if "providers" in data and "provider" in data:
        raise ValueError("OpenCode 同时声明两代模型目录，请先核对配置")
    providers = data.get("providers", data.get("provider"))
    if not isinstance(providers, dict):
        raise ValueError("OpenCode 用户配置没有声明模型目录")
    enabled = data.get("enabled_providers")
    disabled = data.get("disabled_providers", [])
    if not isinstance(disabled, list) or (enabled is not None and not isinstance(enabled, list)):
        raise ValueError("OpenCode 提供商筛选配置无效")
    models = []
    for pid, provider in providers.items():
        if not pid or "/" in pid or not isinstance(provider, dict) or provider.get("disabled"):
            continue
        if pid in disabled or (enabled is not None and pid not in enabled):
            continue
        catalog = provider.get("models")
        if not isinstance(catalog, dict):
            continue
        blocked = provider.get("blacklist", [])
        allowed = provider.get("whitelist", list(catalog))
        if not isinstance(blocked, list) or not isinstance(allowed, list):
            continue
        for mid, model in catalog.items():
            if not mid or not isinstance(model, dict) or model.get("disabled"):
                continue
            if mid in blocked or mid not in allowed:
                continue
            key = f"{pid}/{mid}"
            if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9._:/@+-]{1,254}", key):
                continue
            name = model.get("name")
            modes = model.get("modalities")
            inputs = modes.get("input") if isinstance(modes, dict) else None
            vision = "image" in inputs if isinstance(inputs,list) else None
            if model.get("attachment") is False:
                vision = False
            models.append({"model": key, "name": f"{pid} / {name}" if isinstance(name, str) and name else key,
                           "levels": _levels(model),"vision":vision})
    if not models:
        raise ValueError("OpenCode 用户配置中没有可选模型")
    model = data.get("model", "").split("#", 1)[0]
    variant = mesh_jsonc.parse(mesh_jsonc.read_bytes(_variant_file(path, model))).get("variant", "")
    levels = next((m["levels"] for m in models if m["model"] == model), [])
    current = {"model": model, "effort": variant if variant in levels else ""}
    return raw, {"models": models, "current": current, "scope": "default", "effort_scope": "dispatch",
                 "variant_missing": bool(variant and variant not in levels)}


def sync(change=None):
    path = config_path()
    if change is None:
        return _read(path)[1]
    require_standard_path(path)
    if not path.is_file():
        raise ValueError("未找到可用的 OpenCode 用户 JSON 配置")
    with local_process_lock(path.with_name(".mesh-model.lock")) as locked:
        if not locked:
            raise ValueError("OpenCode 配置正忙")
        raw, state = _read(path)
        current = state["current"]
        if change.get("previous") != current:
            raise ValueError("OpenCode 模型已更改，请刷新")
        field, target = change.get("field"), change.get("value")
        if field == "model":
            if not any(target == m["model"] for m in state["models"]):
                raise ValueError("请选择 OpenCode 配置中列出的模型")
            mesh_jsonc.replace(path, raw, mesh_jsonc.edit(raw, ["model"], target))
        elif field == "effort":
            row = next((m for m in state["models"] if m["model"] == current["model"]), None)
            if row is None or target not in ["", *row["levels"]]:
                raise ValueError("此模型不支持所选强度")
            pref = _variant_file(path, current["model"])
            pref.parent.mkdir(parents=True, exist_ok=True)
            if mesh_jsonc.read_bytes(path) != raw:
                raise ValueError("OpenCode 配置已变更，请刷新")
            mesh_jsonc.replace(pref, mesh_jsonc.read_bytes(pref), json.dumps({"variant":target}).encode())
        else:
            raise ValueError("未知设置项")
        result = _read(path)[1]
        if result["current"][field] != target:
            raise ValueError("OpenCode 用户配置回读不一致")
        return result


def checked_view():
    view = sync()
    if not any(m["model"] == view["current"]["model"] for m in view["models"]) or view["variant_missing"]:
        raise ValueError("OpenCode 模型或派发强度已失效，请重新选择")
    return view


def read_only_turn(exe, *, images=False):
    """Apply host policy to this process only. Never enable auto-approval."""
    version = major(exe)
    if version not in (1, 2):
        raise ValueError("未确认 OpenCode 版本，请在原生客户端手动接管")
    view = checked_view()
    model, variant = view["current"]["model"], view["current"]["effort"]
    if images:
        vision = next(m["vision"] for m in view["models"] if m["model"] == model)
        if vision is False or (version == 1 and vision is not True):
            raise ValueError("该 OpenCode 模型未声明图片支持，请选择支持图片的模型或只传路径")
    allowed = ("read", "glob", "grep")
    if version == 2:
        args = ["--standalone", "--model", model + ("#" + variant if variant else "")]
        config = {"permissions":[{"action":"*", "resource":"*", "effect":"deny"},
                                 *({"action":name, "resource":"*", "effect":"allow"} for name in allowed)]}
    else:
        args = ["--model", model] + (["--variant", variant] if variant else [])
        # V1 merges objects: a blanket deny alone leaves per-tool grants intact.
        denied = ("*", "edit", "write", "apply_patch", "patch", "multiedit", "bash", "shell",
                  "task", "subagent", "external_directory", "skill", "webfetch", "websearch",
                  "list", "codesearch", "code_search", "execute", "question", "todowrite",
                  "lsp", "plan_enter", "plan_exit", "harness_bridge_*")
        config = {"permission":{**dict.fromkeys(denied, "deny"), **dict.fromkeys(allowed, "allow")}}
    return args, {"OPENCODE_CONFIG_CONTENT":json.dumps(config), "OPENCODE_DISABLE_AUTOUPDATE":"true"}
