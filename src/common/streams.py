"""Parse Claude Code and Antigravity stream-json files and conversation logs."""
import json, sys
from pathlib import Path
from urllib.parse import unquote, urlparse


def read_events(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def is_agy_stream(events):
    return bool(events and "event" in events[0])


def token_counts(used):
    """Sum Claude Code's `modelUsage` over all models. Thinking is part of output."""
    return {name: sum(model[key] for model in used.values()) for name, key in (
        ("input_tokens", "inputTokens"),  # only what was neither read from the cache nor written to it
        ("cache_read_tokens", "cacheReadInputTokens"),
        ("cache_write_tokens", "cacheCreationInputTokens"),
        ("output_tokens", "outputTokens"),
    )}


def last_result(path):
    """The final `result` event of a stream-json file, or an empty dict."""
    for event in reversed(read_events(path)):
        if event.get("type") == "result":
            return event
        if event.get("event") == "result":
            return event.get("result") or {}
    return {}


def stream_session(path):
    """The session or conversation ID from a Claude Code or Antigravity stream-json file."""
    result = last_result(path)
    if result.get("session_id"):
        return result["session_id"]
    if result.get("conversation_id"):
        return result["conversation_id"]
    return next((event["conversation_id"] for event in read_events(path) if event.get("conversation_id")), None)


def stream_model(path):
    events = read_events(path)
    return (events[0].get("init") or {}).get("model") if events else None


def longest_message(path, before=None):
    """The main session's longest message, which is its plan. Stop looking at `before` (tool_use id or step_index)."""
    events = read_events(path)
    if is_agy_stream(events):
        texts = {}
        for event in events:
            if event.get("event") != "step_update":
                continue
            update = event.get("step_update") or {}
            idx = update.get("step_index")
            if before is not None and idx is not None and idx >= before:
                continue
            if update.get("step_type") == "agent_response" and update.get("text_delta"):
                key = idx if idx is not None else len(texts)
                texts[key] = texts.get(key, "") + update["text_delta"]
        return max(texts.values(), key=len, default="")
    longest = ""
    for event in events:
        if event.get("type") != "assistant" or event.get("parent_tool_use_id"):
            continue
        for block in event["message"]["content"]:
            if block["type"] == "text":
                longest = max(longest, block["text"], key=len)
            elif before and block.get("id") == before:
                return longest
    return longest


def read_claude_stream(events, path):
    result, trace, names = {}, [], {None: "main"}
    calls = errors = 0
    for event in events:
        if event["type"] == "result":
            result = event
        if event["type"] not in ("assistant", "user"):
            continue
        content = event["message"]["content"]
        if isinstance(content, str):
            continue
        who = names.get(event.get("parent_tool_use_id"), "subagent")
        for block in content:
            if block["type"] == "text" and event["type"] == "assistant":
                trace.append(f"{who}: TEXT {block['text'][:500]}")
            elif block["type"] == "tool_use":
                calls += 1
                if block["name"] in ("Agent", "Task"):
                    names[block["id"]] = block["input"].get("description", "subagent")
                trace.append(f"{who}: {block['name']} {json.dumps(block['input'])[:200]}")
            elif block["type"] == "tool_result" and block.get("is_error"):
                errors += 1
                trace.append(f"{who}: ERROR {str(block['content'])[:300]}")
    if result.get("is_error", True):
        sys.exit(f"Agent failed: {result.get('result', 'no result line')} (see {path})")
    metrics = {
        "cost_usd": round(result["total_cost_usd"], 2),
        # Not `usage`: that covers only the main agent's last turn.
        **token_counts(result["modelUsage"]),
        "subagents": len(names) - 1,
        "tool_calls": calls,
        "tool_errors": errors,
    }
    return metrics, "\n".join(trace)


def read_agy_stream(events, path):
    result, trace, texts = {}, [], {}
    calls = errors = subagents = 0
    for event in events:
        kind = event.get("event")
        if kind == "result":
            result = event.get("result") or {}
        if kind != "step_update":
            continue
        update = event.get("step_update") or {}
        state, step_type = update.get("state"), update.get("step_type")
        idx = update.get("step_index")
        if step_type == "agent_response" and idx is not None and update.get("text_delta"):
            texts[idx] = texts.get(idx, "") + update["text_delta"]
        if state == "ERROR" and step_type == "subagent":
            calls += 1
            subagents += 1
            errors += 1
            name = update.get("tool_name") or "invoke_subagent"
            trace.append(f"main: {name} {{}}")
            trace.append("main: ERROR denied")
            continue
        if state != "DONE":
            continue
        if step_type == "agent_response":
            msg = texts.get(idx, "") if idx is not None else (update.get("text_delta") or "")
            if msg:
                trace.append(f"main: TEXT {msg[:500]}")
        elif step_type == "subagent":
            calls += 1
            subagents += 1
            name = update.get("tool_name") or "invoke_subagent"
            subs = (update.get("subagent_info") or {}).get("subagents") or []
            trace.append(f"main: {name} {json.dumps(subs[0] if subs else {})[:200]}")
        elif step_type == "tool":
            calls += 1
            info = update.get("tool_info") or {}
            name = update.get("tool_name") or info.get("name", "tool")
            params = info.get("parameters") or {}
            if name in ("invoke_subagent", "Agent", "Task"):
                subagents += 1
            trace.append(f"main: {name} {json.dumps(params)[:200]}")
            err = update.get("error") or info.get("error") or (info.get("output") if info.get("is_error") else None)
            if err:
                errors += 1
                trace.append(f"main: ERROR {str(err)[:300]}")
    if result.get("status") != "SUCCESS":
        sys.exit(f"Agent failed: {result.get('status', 'no result line')} (see {path})")
    usage = result.get("usage") or {}
    metrics = {
        "input_tokens": usage.get("input_tokens", 0),
        "cache_read_tokens": usage.get("cache_read_tokens", 0),
        "output_tokens": usage.get("output_tokens", 0),
        **({"thinking_tokens": usage["thinking_tokens"]} if "thinking_tokens" in usage else {}),
        "subagents": subagents,
        "tool_calls": calls,
        "tool_errors": errors,
    }
    return metrics, "\n".join(trace)


def read_stream(path):
    """Return (metrics, trace) from a Claude Code or Antigravity stream-json file."""
    events = read_events(path)
    if is_agy_stream(events):
        return read_agy_stream(events, path)
    return read_claude_stream(events, path)


def agy_log_numbers(entries):
    """Count tokens and tool calls in the log of one or more Antigravity conversations."""
    replies = [entry for entry in entries if entry.get("type") == "PLANNER_RESPONSE"]
    return {
        **{name: sum(reply.get(name) or 0 for reply in replies) for name in ("input_tokens", "cache_read_tokens", "output_tokens")},
        "tool_calls": sum(isinstance(call, dict) for reply in replies for call in reply.get("tool_calls") or []),
        "tool_errors": sum(bool(entry.get("type") == "GENERIC" and entry.get("error")) for entry in entries),
    }


def agy_subagent_numbers(streams):
    """Count what the subagents used: an Antigravity stream covers only the main conversation."""
    updates = [event.get("step_update") or {} for path in streams for event in read_events(path)]
    logs = dict.fromkeys(
        Path(unquote(urlparse(sub["log_uri"]).path))
        for update in updates if update.get("state") == "DONE"
        for sub in (update.get("subagent_info") or {}).get("subagents") or [] if sub.get("log_uri")
    )
    return agy_log_numbers([entry for log in logs if log.exists() for entry in read_events(log)])


def agy_usage_before(streams, before_idx):
    """Sum token counts of DONE steps before `before_idx` across Antigravity streams."""
    keys = ("input_tokens", "cache_read_tokens", "output_tokens", "thinking_tokens")
    totals, seen_thinking = {key: 0 for key in keys}, False
    for path in streams:
        for event in read_events(path):
            if event.get("event") != "step_update":
                continue
            update = event.get("step_update") or {}
            idx = update.get("step_index")
            if update.get("state") != "DONE" or not update.get("usage"):
                continue
            if before_idx is not None and idx is not None and idx >= before_idx:
                continue
            for key in keys:
                if key in update["usage"]:
                    totals[key] += update["usage"][key]
                    if key == "thinking_tokens":
                        seen_thinking = True
    if not seen_thinking:
        totals.pop("thinking_tokens", None)
    return totals
