"""Only classify client errors. A silent turn, an ordinary 429 or a tip to check usage is not a quota signal."""
import re
import time

_USAGE = re.compile(
    r"\b(?:usage[_ -]?limit[_ -]?(?:exceeded|reached)|insufficient_quota|"
    r"(?:apiKey|project|organization|gateway)SpendLimitExceeded|"
    r"(?:workspace_(?:owner|member)_)?credits_depleted|"
    r"quota(?:[ _-](?:has been|is))?[ _-](?:exceeded|exhausted|reached|depleted)|"
    r"(?:exceeded|hit|reached)(?:\s+(?:your|the|a|current|codex|individual|monthly|weekly|5[- ]hour|5h)){0,5}"
    r"\s+(?:usage limit|quota)|billing_hard_limit_reached)\b|"
    r"(?:已(?:经)?达到|已达|超出|触及|用完)(?:了|本次|当前|本期|账户|账号|本周|5\s*小时|的)*"
    r"(?:使用上限|用量上限|额度上限|使用限额|配额上限)|(?:配额|额度)(?:已|已经)?(?:耗尽|用尽|用完|不足|受限)|"
    r"报告额度限制|使用上限已达", re.I)
_NEGATED = re.compile(r"\b(?:not|never|without|no|haven't|didn't|hasn't|wasn't)\s+(?:yet\s+)?"
                      r"(?:hit|reached|exceeded|quota|usage limit)\b|"
                      r"(?:尚未|没有|未|并非|不是)(?:已)?(?:达到|达|超出|触及|配额|额度)", re.I)


def is_quota_error(error):
    text = str(error or "")[:8192]
    return bool(_USAGE.search(_NEGATED.sub(" ", text)))


def exhausted_window(snapshot, model=None, now=None):
    """Do not infer a 300-minute window from the word 'primary' or from another product."""
    if not isinstance(snapshot,dict):
        return {}
    slug = snapshot.get("normalModelSlug")
    if slug and slug != model:
        return {}
    if not slug and snapshot.get("limitId") not in (None, "", "codex"):
        return {}
    now = time.time() if now is None else now
    hits = []
    for key in ("primary","secondary"):
        row = snapshot.get(key)
        if not isinstance(row,dict):
            continue
        pct, minutes, reset = (row.get(k) for k in ("usedPercent","windowDurationMins","resetsAt"))
        if type(pct) not in (int,float) or pct < 100 or type(minutes) is not int or not 1 <= minutes <= 525600:
            continue
        record = {"minutes":minutes}
        if type(reset) is int:
            if reset <= now:
                continue
            if reset <= now + minutes * 60 + 300:
                record["reset"] = reset
        hits.append(record)
    return hits[0] if len(hits) == 1 else {}


def codex_notice(error, accepted, window=None):
    if not is_quota_error(error):
        return ""
    prefix = "Codex 已送达，额度受限" if accepted else "Codex 额度受限，未确认接单"
    if window and window.get("minutes"):
        n = int(window["minutes"])
        prefix += f"（{n//60} 小时窗口）" if n % 60 == 0 else f"（{n} 分钟窗口）"
        if window.get("reset"):
            prefix += "，客户端报告重置时间 " + time.strftime("%Y-%m-%d %H:%M", time.localtime(window["reset"]))
    return prefix + "。请等额度恢复后重试该成员，或手动改派。"
