"""Small, lossless JSON/JSONC member edits for user-owned client settings."""
import json
import os
import re
import tempfile
import time
from pathlib import Path

# Mask comments instead of removing them so raw_decode offsets stay valid.
_TOKEN = re.compile(r'"(?:\\.|[^"\\])*"|//[^\r\n]*|/\*[\s\S]*?(?:\*/|\Z)')
_TRAILING = re.compile(r'"(?:\\.|[^"\\])*"|,(?=\s*[}\]])')
DELETE = object()


def masked(text):
    def comment(match):
        token = match[0]
        if token.startswith('"'):
            return token
        if token.startswith("/*") and (len(token) < 4 or not token.endswith("*/")):
            raise ValueError("配置注释未闭合")
        return " " * len(token)
    text = _TOKEN.sub(comment, text)
    return _TRAILING.sub(lambda m: " " if m[0] == "," else m[0], text)


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("配置存在同名字段，无法安全修改")
    return result


def parse(raw):
    text = raw.decode("utf-8-sig")
    result = json.loads(masked(text), object_pairs_hook=_unique) if text.strip() else {}
    if not isinstance(result, dict):
        raise ValueError("客户端配置应为 JSON 对象")
    return result


def edit(raw, path, value):
    """Change one object member. Preserve spacing, comments, encoding and unrelated fields."""
    data = parse(raw)
    text = raw.decode("utf-8-sig")
    if not text.strip():
        text += "{}\n"
    view = masked(text)
    decoder = json.JSONDecoder()

    def skip(i):
        while i < len(view) and view[i].isspace():
            i += 1
        return i

    def change(start, keys, obj):
        name, *rest = keys
        if not isinstance(obj, dict):
            raise ValueError("客户端配置字段类型不匹配")
        if name not in obj:
            if value is DELETE:
                return text
            nested = value
            for key in reversed(rest):
                nested = {key: nested}
            new = json.dumps(name) + ": " + json.dumps(nested, ensure_ascii=False)
            return text[:start+1] + new + ("," if obj else "") + text[start+1:]
        prev = None
        i = skip(start + 1)
        while view[i] != "}":
            key, k = decoder.raw_decode(view, i)
            begin = skip(skip(k) + 1)
            _, end = decoder.raw_decode(view, begin)
            sep = skip(end)
            if key == name:
                if rest:
                    return change(begin, rest, obj[key])
                if value is not DELETE:
                    return text[:begin] + json.dumps(value, ensure_ascii=False) + text[end:]
                # With a trailing comma keep it after the preceding item, unless
                # removing the sole item. Whitespace/comments after it are safe.
                if view[sep] == ",":
                    return text[:i] + text[end:sep] + text[sep+1:]
                if prev is not None:
                    return text[:prev] + text[prev+1:i] + text[end:]
                tail = masked(text[end:sep] + "}")
                comma = _TOKEN.sub(lambda m: " " * len(m[0]), text[end:sep]).find(",")
                if comma >= 0 and tail.strip() == "}":
                    return text[:i] + text[end:end+comma] + text[end+comma+1:]
                return text[:i] + text[end:]
            prev = sep
            i = skip(sep + 1)
        raise ValueError("配置字段无法定位")

    updated = change(skip(0), path, data)
    result = updated.encode("utf-8-sig" if raw.startswith(b"\xef\xbb\xbf") else "utf-8")
    parse(result)
    return result


def _is_link(p: Path) -> bool:
    from bridge_config import is_symlink_or_junction
    return is_symlink_or_junction(p)


def _reject_links(path: Path) -> None:
    for cand in (path, path.parent, path.parent.parent):
        if os.name != "nt" and str(cand) in ("/var", "/tmp", "/etc"):
            continue
        if _is_link(cand):
            raise ValueError("不自动改写链接配置")


def read_bytes(path):
    _reject_links(path)
    return path.read_bytes() if path.exists() else b""


def replace(path: Path, before: bytes, content: bytes):
    """Fail on concurrent edits. Retry transient Windows sharing conflicts only."""
    _reject_links(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    _reject_links(path)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as fp:
        tmp = Path(fp.name)
        try:
            os.chmod(tmp, 0o600)
            fp.write(content)
            fp.flush()
        except BaseException:
            fp.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        for delay in (0.02, 0.05, 0.1, 0.2, None):
            if read_bytes(path) != before:
                raise ValueError("客户端配置已变更，请刷新后重试")
            try:
                tmp.replace(path)
                return
            except PermissionError:
                if delay is None:
                    raise ValueError("客户端配置正忙，请稍后重试") from None
                time.sleep(delay)
    finally:
        tmp.unlink(missing_ok=True)
