"""Opt-in Antigravity CLI preference sync. No edits to desktop client state."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from bridge_config import STATE_DIR, local_process_lock


def settings_path():
    return Path.home() / ".gemini" / "antigravity-cli" / "settings.json"


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("CLI 设置存在重复字段，未写入")
    return obj


def _is_link(p: Path) -> bool:
    from bridge_config import is_symlink_or_junction
    return is_symlink_or_junction(p)


def _read(path):
    if _is_link(path) or _is_link(path.parent) or _is_link(path.parent.parent):
        raise ValueError("请核对 CLI 设置文件")
    try:
        if not path.exists():
            return None, ""
        if not path.is_file() or path.stat().st_size > 1_048_576:
            raise ValueError("请核对 CLI 设置文件")
        raw = path.read_bytes()
        data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique)
        value = data.get("model", "") if isinstance(data, dict) else None
        if not isinstance(value, str) or len(value) > 256:
            raise ValueError("请核对 CLI 设置文件")
        return raw, value
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError):
        raise ValueError("请核对 CLI 设置文件") from None


def _match(rows, label):
    candidates = [row for row in rows if label in (row["name"], row["raw_id"])]
    return candidates[0] if len(candidates) == 1 else None


def read_selection(rows, path=None):
    if not rows:
        return {"status": "unavailable", "model": ""}
    try:
        _, label = _read(path or settings_path())
    except ValueError:
        return {"status": "invalid", "model": ""}
    if not label:
        return {"status": "ready", "model": ""}
    row = _match(rows, label)
    if not row:
        return {"status": "unmatched", "model": ""}
    return {"status": "ready", "model": row["raw_id"]}


def _with_model(raw, label):
    """Update the top-level string only. Preserve unrelated settings and formatting."""
    value = json.dumps(label, ensure_ascii=False)
    if not raw:
        return ('{"model": ' + value + '}\n').encode()
    text = raw.decode("utf-8")
    decoder = json.JSONDecoder()
    first = idx = text.index("{") + 1
    while text[idx:].lstrip()[:1] != "}":
        key, idx = decoder.raw_decode(text, text.index('"', idx))
        idx = text.index(":", idx) + 1
        while text[idx].isspace():
            idx += 1
        _, end = decoder.raw_decode(text, idx)
        if key == "model":
            return (text[:idx] + value + text[end:]).encode()
        idx = end
    comma = "" if text[first:].lstrip().startswith("}") else ","
    return (text[:first] + '"model": ' + value + comma + text[first:]).encode()


def update_selection(rows, previous, model, path=None):
    path = path or settings_path()
    choice = next((r for r in rows if r["raw_id"] == model), None)
    if not rows or (model and (not choice or _match(rows, choice["name"]) != choice)):
        raise ValueError("CLI 未返回唯一对应的模型，请先刷新")
    label = choice["name"] if model else ""
    with local_process_lock(STATE_DIR / "agy-prefs.lock") as locked:
        if not locked:
            raise ValueError("CLI 设置正忙，请稍后重试")
        raw, _ = _read(path)
        if read_selection(rows, path) != {"status": "ready", "model": previous}:
            raise ValueError("CLI 默认模型已变化，请刷新")
        content = _with_model(raw, label)
        if content == raw or (not model and raw is None):
            return
        try:
            path.parent.mkdir(exist_ok=True, parents=True)
            fd, name = tempfile.mkstemp(dir=path.parent, prefix=".mesh-agy-")
            temp = Path(name)
            try:
                with os.fdopen(fd, "wb") as output:
                    output.write(content)
                    output.flush()
                    os.fsync(output.fileno())
                if _read(path)[0] != raw:
                    raise ValueError("CLI 设置已变化，请刷新")
                os.replace(temp, path)
            finally:
                temp.unlink(missing_ok=True)
            if _read(path)[1] != label or read_selection(rows, path)["model"] != model:
                raise ValueError("CLI 设置回读不一致")
        except OSError:
            raise ValueError("CLI 设置未能确认，请核对客户端") from None
