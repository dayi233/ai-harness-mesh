"""ACP v1 session model selectors for hosts owning an existing ACP transport.

Pass the configOptions from session/new or session/load, and forward
session/update params to notify(). rpc(method, params) returns the decoded
result object and should have a timeout. Discard the adapter at disconnect.
https://agentclientprotocol.com/protocol/v1/session-config-options
"""
from threading import Lock

ACP_PROTOCOL_VERSION = 1
SUPPORTED_ACP_VERSIONS = (1,)


def negotiate_version(host_versions):
    """Return highest mutually supported ACP protocol version, or raise ValueError."""
    if not isinstance(host_versions, (list, tuple)) or not host_versions:
        raise ValueError("ACP 宿主未提供协议版本")
    common = [int(v) for v in host_versions if isinstance(v, int) and int(v) in SUPPORTED_ACP_VERSIONS]
    if not common:
        raise ValueError("ACP 协议版本不兼容")
    return max(common)


def _selector(options, category):
    for item in options:
        if item.get("type") != "select" or (item.get("category") or item.get("id")) != category:
            continue
        choices = {}
        for group in item["options"]:
            for row in group.get("options", [group]):
                value = row["value"]
                if not isinstance(value, str) or not value or value in choices:
                    raise ValueError("ACP 选项 ID 无效或重复")
                choices[value] = row.get("name") or value
        if not item["id"] or item["currentValue"] not in choices:
            raise ValueError("ACP 选项与当前设置不一致")
        return item["id"], item["currentValue"], choices
    return None, "", {}


class AcpSession:
    def __init__(self, rpc, sid, config_options):
        if not sid:
            raise ValueError("缺少 ACP 会话 ID")
        self.sid = sid
        self._rpc = rpc
        self._writer = Lock()
        self._lock = Lock()
        self._revision = 0
        self._replace(config_options)

    def _replace(self, options):
        self._revision += 1
        self._selectors = {}
        try:
            model = _selector(options, "model")
            effort = _selector(options, "thought_level")
        except (TypeError, KeyError, AttributeError) as exc:
            raise ValueError("无法读取 ACP 配置") from exc
        if model[0] and model[0] != effort[0]:
            self._selectors = {"model": model, "effort": effort}

    def notify(self, params):
        update = params.get("update", {})
        if params.get("sessionId") != self.sid or update.get("sessionUpdate") != "config_option_update":
            return False
        with self._lock:
            self._replace(update.get("configOptions"))
        return True

    def _read(self):
        if not self._selectors:
            raise ValueError("当前 ACP 会话未提供有效模型选择器")
        _, model, models = self._selectors["model"]
        _, effort, levels = self._selectors["effort"]
        return {
            "scope": "session",
            "current": {"model": model, "effort": effort},
            "models": [{"model": key, "name": name, "levels": list(levels) if key == model else []}
                       for key, name in models.items()],
        }

    def sync(self, change=None):
        if change is None:
            with self._lock:
                return self._read()
        with self._writer:
            with self._lock:
                current = self._read()["current"]
                if current != change.get("previous"):
                    raise ValueError("ACP 会话已变更，请刷新")
                field, value = change.get("field"), change.get("value")
                if field not in ("model", "effort") or not isinstance(value, str):
                    raise ValueError("未知 ACP 选项")
                config_id, _, choices = self._selectors[field]
                if value not in choices:
                    raise ValueError("ACP 未提供该选项")
                revision = self._revision
            # Never block the transport's notification thread while awaiting RPC.
            try:
                result = self._rpc("session/set_config_option", {
                    "sessionId": self.sid, "configId": config_id, "value": value,
                })
            except Exception:
                with self._lock:
                    if self._revision == revision:
                        self._selectors = {}
                raise
            with self._lock:
                if self._revision == revision:
                    self._replace(result.get("configOptions") if isinstance(result, dict) else None)
                state = self._read()
                if state["current"][field] != value:
                    raise ValueError("ACP 未确认更改，请核对会话")
                return state

    def cancel(self):
        """Send ACP `session/cancel` to abort an active turn on this session."""
        return self._rpc("session/cancel", {"sessionId": self.sid})
