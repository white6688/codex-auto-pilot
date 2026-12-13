"""Native Goal continuation policy. No goal creation, edits to objectives or budgets."""

import json

from core import digest

WAKE = (
    "仅当本会话原有 Goal 仍处于 active 时，按其原目标、进度、预算和权限继续。"
    "先核对已完成的工作，避免重复执行。若目标已暂停、结束或不存在，请停止，不要创建或修改目标。"
)


def signature(g):
    return (
        digest(
            json.dumps(
                [
                    g.get(k)
                    for k in ("threadId", "createdAt", "objective", "tokenBudget")
                ]
            )
        )
        if g
        else ""
    )


def eligible(g, j, turn):
    if not g:
        return False
    if j["kind"] == "usageLimitExceeded":
        if g.get("status") != "usageLimited":
            return False
    elif j["kind"] == "httpConnectionFailed" and g.get("status") == "blocked":
        info = (turn.get("error") or {}).get("codexErrorInfo")
        if not isinstance(info, dict) or (info.get("httpConnectionFailed") or {}).get(
            "httpStatusCode"
        ) not in (408, 500, 502, 503, 504):
            return False
    else:
        return False
    if (
        g.get("threadId") != j["tid"]
        or not g.get("objective")
        or not g.get("createdAt")
    ):
        return False
    if (
        not turn.get("completedAt")
        or not g.get("updatedAt")
        or abs(turn["completedAt"] - g["updatedAt"]) > 10
    ):
        return False
    used = g.get("tokensUsed")
    return (
        type(used) is int
        and used >= 0
        and (
            g.get("tokenBudget") is None
            or type(g["tokenBudget"]) is int
            and used < g["tokenBudget"]
        )
    )


def matches_active(before, after):
    return (
        after
        and after.get("status") == "active"
        and signature(before) == signature(after)
        and all(
            before.get(k) == after.get(k) for k in ("tokensUsed", "timeUsedSeconds")
        )
    )


def activate(r, tid, before):
    # Omitted fields have explicit Keep semantics in the native protocol.
    result = r.call(
        "thread/goal/set", threadId=tid, status="active", origin="automatic"
    )
    after = result.get("goal")
    return after if matches_active(before, after) else None


def unchanged_active(j, g):
    return (
        g
        and g.get("status") == "active"
        and signature(g) == j["native"]
        and g.get("tokensUsed") == j["prior_tokens"]
        and g.get("timeUsedSeconds") == j["prior_seconds"]
    )


def confirmed(j, turns, g):
    """Tie a wake to the original failed turn, actual execution and native accounting."""
    if (
        not g
        or signature(g) != j["native"]
        or g.get("tokensUsed", 0) <= j["prior_tokens"]
    ):
        return False
    for i, t in enumerate(turns[:-1]):
        if turns[i + 1]["id"] != j["turn"]:
            continue
        return t["status"] == "completed" and any(
            x["type"] == "userMessage" and x.get("clientId") == j["msg"]
            for x in t["items"]
        )
    return False
