"""Parse only the public parts of native Antigravity turns and keep their scope explicit."""
from __future__ import annotations

from hashlib import sha256
import re
import time

from bridge_config import agy_model_id


# Keep exact IDs. In particular, "hydrogen-tiered" is not the Hydrogen selector.
_FAMILIES = {
    "gemini-4-neon": "Gemini Neon",
    "gemini-4-carbon": "Gemini Carbon",
    "gemini-helium": "Gemini Helium",
    "gemini-4-hydrogen": "Gemini Hydrogen",
    "claude-sonnet-5-5": "Claude Sonnet 5.5",
    "claude-opus-5-5": "Claude Opus 5.5",
}
_LEVELS = {"Low": "low", "Medium": "medium", "High": "high", "Extra High": "xhigh"}
_SETTING = re.compile(
    r"^The user changed setting \x60Model Selection\x60"
    r" from [^\r\n<>]{1,120}? to ([A-Za-z0-9 .-]{1,64}) \((Low|Medium|High|Extra High)\)\.(?:\s|$)"
)


def model_effort(model):
    family, _, level = str(model or "").rpartition("-")
    if family not in _FAMILIES or level not in _LEVELS.values():
        return ""
    if level == "xhigh" and family in {"gemini-4-carbon", "claude-sonnet-5-5", "claude-opus-5-5"}:
        return ""
    return level


def native_input(content):
    """Split the host envelope. Never forward metadata, settings prose or system context."""
    text = str(content or "").strip()
    if not text.startswith("<USER_REQUEST>"):
        if text.startswith(("<ADDITIONAL_METADATA>", "<USER_SETTINGS_CHANGE>")):
            return "", ""
        return text, ""
    body, end, tail = text[len("<USER_REQUEST>"):].rpartition("</USER_REQUEST>")
    if not end:
        return "", ""
    choice = ""
    block = re.search(r"(?:^|\n)<USER_SETTINGS_CHANGE>\s*([^<>]{1,1024})</USER_SETTINGS_CHANGE>\s*$", tail)
    if block:
        match = _SETTING.match(block[1].strip())
        if match:
            label, strength = match.groups()
            family = next((f for f, name in _FAMILIES.items() if name == label), None)
            candidate = f"{family}-{_LEVELS[strength]}"
            if family and model_effort(candidate):
                choice = candidate
    return body.strip(), choice


def actual_id(step):
    try:
        return agy_model_id(step.get("model"))
    except ValueError:
        return ""


def report_turn(bus, entry, chosen, *, message_id, requested, next_model, native=False):
    """Never apply the user's next dispatch choice to an earlier native reply."""
    actual = actual_id(chosen)
    origin = "desktop" if native else "mesh"
    bus.record_model_trace(
        "antigravity", thread_id=entry["thread_id"], requested_model=requested,
        requested_effort=model_effort(requested), actual_model=actual,
        actual_effort=model_effort(actual), next_pending_model=next_model,
        next_pending_effort=model_effort(next_model), message_id=message_id,
        source="native_guidance" if native else "host_reply",
        verification="host_reported" if native else "dispatch_only",
    )
    previous = entry.get("recent_actual")
    seen = [actual, entry.get("last_model"), *(previous if isinstance(previous, list) else [])]
    entry["recent_actual"] = list(dict.fromkeys(m for m in seen if isinstance(m, str) and m))[:24]
    entry.update(last_model=actual, last_requested_model=requested,
                 last_reported_at=time.time(), last_origin=origin,
                 last_model_step=chosen["step_index"])
    return actual


def mirror_native(bus, conversation_id, entry, step, *, text, response=None):
    """Deduplicate a native step even when the sidecar stops before saving its JSON state."""
    tid = entry["thread_id"]
    key = sha256((conversation_id + "/" + str(step["step_index"])).encode("utf-8")).hexdigest()[:24]
    is_answer = response is not None
    origin = ("Antigravity native reply " if is_answer else "Antigravity native guidance ") + key
    with bus.transaction() as conn:
        existing = conn.execute(
            "SELECT message_id FROM messages WHERE thread_id=? AND authorization_source=? AND sender=? AND kind=?",
            (tid, origin, "antigravity" if is_answer else "user", "status" if is_answer else "guidance"),
        ).fetchone()
        if existing:
            return existing[0], False
        msg = bus.send_message(
            sender="antigravity" if is_answer else "user",
            recipient="user" if is_answer else "antigravity",
            kind="status" if is_answer else "guidance",
            subject="[antigravity 端内回复]" if is_answer else "[antigravity 端内人工指导]",
            body=text, thread_id=tid, authorization_source=origin, allow_duplicate=True,
        )
        if not is_answer:
            # Native input already went to the host. It must never be dispatched again.
            bus.ack_messages("antigravity", [msg["message_id"]])
        return msg["message_id"], True
