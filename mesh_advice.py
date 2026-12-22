"""Mission planning only. Advice never writes to host settings or authorizes dispatch."""
import time

_LEVELS = ("minimal", "low", "medium", "high", "xhigh", "max")
_PHASES = ("proposal", "review", "handoff")


def remember_default(bus, agent, view):
    """Keep only a short-lived snapshot of the selected default. Never use a bound thread."""
    if not hasattr(bus, "_effort_advice"):
        bus._effort_advice = {}
    cache = bus._effort_advice
    cache.pop(agent, None)
    if not view or view.get("variant_missing") or view.get("available") is False:
        return
    if agent == "antigravity":
        if (view.get("catalog_source") != "agy_cli" or view.get("catalog_stale")
                or view.get("dispatch_blocked")):
            return
        model = view.get("model")
        row = next((r for r in view.get("catalog", []) if r.get("raw_id")==model
                    and r.get("source")=="agy_cli"), {})
        levels = [v.get("effort") for v in row.get("effort_variants", [])]
    else:
        model = (view.get("current") or {}).get("model")
        row = next((r for r in view.get("models", []) if r.get("model")==model), {})
        levels = row.get("levels") or []
    options = [level for level in _LEVELS if level in levels]
    if model and len(options)>1:
        cache[agent] = time.monotonic(), dict(model=model, options=options)


def recent_defaults(bus):
    now = time.monotonic()
    return {a:row for a,(at,row) in getattr(bus,"_effort_advice",{}).copy().items()
            if 0 <= now-at <= 60}


def recommend(members, mode, preset, readiness, defaults):
    """Suggest only known tiers. Do not pick a higher tier solely because it exists."""
    plans = {}
    for i, aid in enumerate(members):
        source = defaults.get(aid) or {}
        levels = [k for k in _LEVELS if k in source.get("options", ())]
        phases = ["proposal"]
        if mode=="full_team":
            phases.append("review")
        if not i:
            phases.append("handoff")
        busy = readiness[aid].get("state")=="busy"
        limited = bool((readiness[aid].get("telemetry") or {}).get("last_quota_rejection"))
        def choose(phase):
            if len(levels)<2 or limited:
                return ""
            if preset=="cost_saving":
                preferred = ["low", "minimal", "medium"]
            elif mode=="full_team" and phase in ("review","handoff"):
                preferred = ["high","medium"]
            elif mode=="quick_review" or busy:
                preferred = ["low","medium"]
            else:
                preferred = ["medium","low"]
            return next((k for k in preferred if k in levels), "")
        reason = ("最近一次请求遇到额度限制，先核对剩余额度" if limited else
                  "没有可核对的当前模型档位，沿用宿主设置" if len(levels)<2 else
                  "优先减少用量，实际成本以宿主回报为准" if preset=="cost_saving" else
                  "提案先独立分析，互评和汇总重点核对争议" if mode=="full_team" else
                  "快速复核聚焦指定问题" if mode=="quick_review" else
                  "单人任务优先保持适中的推理强度")
        plans[aid] = dict(model=source.get("model",""), options=[] if limited else levels,
                          stages={p:choose(p) for p in phases}, reason=reason)
    return plans


def validate_brief(advice, participants):
    if not isinstance(advice, dict):
        raise ValueError("Invalid stage advice")
    for agent, stages in advice.items():
        if (agent not in participants or not isinstance(stages,dict)
                or any(k not in _PHASES or value not in _LEVELS for k,value in stages.items())):
            raise ValueError("Invalid stage or effort in planning advice")
