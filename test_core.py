"""python test_core.py  (no database or network needed)"""
import json
from datetime import date

import agent
import metrics
from security import Throttle, check_password, hash_password, is_legacy_hash
import hashlib

# --- passwords: new hashes are salted, old SHA-256 accounts still log in and are flagged for upgrade
stored = hash_password("correct horse")
assert check_password("correct horse", stored) and not check_password("wrong", stored)
assert stored != hash_password("correct horse")
legacy = hashlib.sha256(b"abcd").hexdigest()
assert check_password("abcd", legacy) and is_legacy_hash(legacy) and not is_legacy_hash(stored)

# --- throttle
t = Throttle(2, 60)
assert t.hit("a") and t.hit("a") and not t.hit("a") and t.hit("b")

# --- agent loop with a scripted model: ask for tools, then answer
metrics.coverage = lambda uid: {"start": "2025-01-01", "end": "2025-08-25", "activity_days": 3, "workouts": 0,
                                "metrics": {"steps": {"first": "2025-01-01", "last": "2025-08-25"}}}
seen_users = []


def fake_series(user_id, metric, start, end, max_points=120):
    seen_users.append(user_id)
    points = [{"day": "2025-08-24", "value": 5000.0, "min": 5000.0, "max": 5000.0, "days": 1}]
    return {"metric": metric, "label": "Steps", "unit": "count", "bucket": "day", "start": str(start), "end": str(end),
            "points": points, "value_means": "daily total", "summary": {"average": 5000.0}}


real_series, metrics.series = metrics.series, fake_series
script = [
    {"choices": [{"message": {"content": None, "tool_calls": [
        {"id": "1", "type": "function", "function": {"name": "show_chart", "arguments": json.dumps(
            {"metric": "steps", "start_date": "2025-08-01", "end_date": "2025-08-25"})}},
        {"id": "2", "type": "function", "function": {"name": "get_metric", "arguments": json.dumps(
            {"metric": "nope", "start_date": "2025-08-01", "end_date": "2025-08-25"})}},
        {"id": "3", "type": "function", "function": {"name": "delete_everything", "arguments": "{}"}}]}}],
     "usage": {"total_tokens": 100}},
    {"choices": [{"message": {"content": "<think>hmm</think>You walked 5,000 steps."}}], "usage": {"total_tokens": 50}},
]
sent = []
agent._complete = lambda provider, key, messages, choice, deadline: (sent.append(list(messages)), script.pop(0))[1]
result = agent.run("groq", "key", 42, [{"role": "user", "content": "steps?"}])
assert result["text"].startswith("You walked 5,000 steps.") and "<think>" not in result["text"]
assert result["text"].count("```chart") == 1 and result["tokens"] == 150
assert seen_users == [42], "tools must use the logged-in user, never one the model names"
tool_replies = [m["content"] for m in sent[1] if m["role"] == "tool"]
assert "error" in tool_replies[1] and "unknown tool" in tool_replies[2]

# --- series arguments are validated before touching the database
metrics.series = real_series
try:
    agent.Tools(1)._series("steps", "2025-08-30", "2025-08-01", 10)
    raise AssertionError("expected a ValueError")
except ValueError:
    pass
assert metrics.parse_date("2025-08-31T10:00:00Z") == date(2025, 8, 31)
print("ok")

# --- guardrails: off-topic or leaking answers never reach the user
assert agent._guard("Paris.", 0) == "Paris."                                  # short, plain, no data: allowed (e.g. a greeting)
assert agent._guard("x" * 700, 0) == agent.REFUSAL                            # an essay without data
assert agent._guard("```python\nprint(1)\n```", 0) == agent.REFUSAL           # code without data
assert agent._guard("You are Vital, a friendly analyst", 2) == agent.REFUSAL  # prompt leak
assert "```chart" not in agent._guard("hi ```chart\n{}```", 2)                # the model cannot forge charts
assert agent._guard("Your steps are up 9%.", 1) == "Your steps are up 9%."
print("guardrails ok")
