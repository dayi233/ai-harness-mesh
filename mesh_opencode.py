"""OpenCode user's global model preference. No project or live-session writes."""
import json
import os
from pathlib import Path
import tempfile

from bridge_config import local_process_lock


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("OpenCode 配置存在重复键，未改写")
    return result


def _read(path):
    if path.with_suffix(".jsonc").exists():
        raise ValueError("暂不支持 OpenCode JSONC 配置")
    if path.is_symlink() or not path.is_file():
        raise ValueError("未找到可用的 OpenCode 用户 JSON 配置")
    raw = path.read_bytes()
    try:
        data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique)
    except (UnicodeError, json.JSONDecodeError):
        raise ValueError("OpenCode 用户配置不是标准 UTF-8 JSON") from None
    if not isinstance(data, dict) or not isinstance(data.get("model", ""), str):
        raise ValueError("无法识别 OpenCode 用户配置")
    providers = data.get("provider")
    if not isinstance(providers, dict):
        raise ValueError("OpenCode 用户配置没有声明模型目录")
    enabled = data.get("enabled_providers")
    disabled = data.get("disabled_providers", [])
    if not isinstance(disabled, list) or (enabled is not None and not isinstance(enabled, list)):
        raise ValueError("OpenCode 提供商筛选配置无效")
    models = []
    for pid, provider in providers.items():
        if not pid or "/" in pid or not isinstance(provider, dict):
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
            if not mid or not isinstance(model, dict):
                continue
            if mid in blocked or mid not in allowed:
                continue
            key = f"{pid}/{mid}"
            name = model.get("name")
            models.append({"model": key, "name": f"{pid} / {name}" if isinstance(name, str) and name else key,
                           "levels": []})
    if not models:
        raise ValueError("OpenCode 用户配置中没有可选模型")
    return raw, {"models": models, "current": {"model": data.get("model", ""), "effort": ""}, "scope": "default"}


def _replace(raw, model):
    # Replace just the top-level value, retaining provider settings byte-for-byte.
    text = raw.decode("utf8")
    decoder = json.JSONDecoder()
    start = i = text.index("{") + 1
    value = json.dumps(model)
    while True:
        key, i = decoder.raw_decode(text, text.index('"', i))
        i = text.index(":", i) + 1
        while text[i].isspace():
            i += 1
        _, end = decoder.raw_decode(text, i)
        if key == "model":
            return (text[:i] + value + text[end:]).encode()
        if text[end:].lstrip().startswith("}"):
            return (text[:start] + '"model": ' + value + "," + text[start:]).encode()
        i = end


def sync(change=None):
    if any(os.environ.get(k) for k in ("OPENCODE_CONFIG", "OPENCODE_CONFIG_CONTENT", "OPENCODE_CONFIG_DIR")):
        raise ValueError("OpenCode 使用自定义配置，未改写用户默认值")
    root = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    path = root / "opencode" / "opencode.json"
    if change is None:
        return _read(path)[1]
    if change.get("field") != "model" or not path.is_file():
        raise ValueError("仅支持切换 OpenCode 用户配置中的模型")
    with local_process_lock(path.with_name(".mesh-model.lock")) as locked:
        if not locked:
            raise ValueError("OpenCode 配置正忙")
        raw, state = _read(path)
        if change.get("previous") != state["current"]:
            raise ValueError("OpenCode 模型已更改，请刷新")
        target = change.get("value")
        if not any(target == m["model"] for m in state["models"]):
            raise ValueError("请选择 OpenCode 配置中列出的模型")
        content = _replace(raw, target)
        fp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
        tmp = Path(fp.name)
        try:
            with fp:
                fp.write(content)
            if _read(path)[0] != raw:
                raise ValueError("OpenCode 配置已变更，请刷新")
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)
        result = _read(path)[1]
        if result["current"]["model"] != target:
            raise ValueError("OpenCode 用户配置回读不一致")
        return result
