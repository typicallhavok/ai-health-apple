"""Chats, messages and per-user usage limits around the agent."""
import os
import re

import agent
from database import execute, fetch_all, fetch_one, get_connection

PROMPTS_PER_DAY = int(os.getenv("USER_PROMPTS_PER_DAY", "2"))
TOKENS_PER_DAY = int(os.getenv("USER_TOKENS_PER_DAY", "40000"))
GLOBAL_PROMPTS_PER_DAY = int(os.getenv("GLOBAL_PROMPTS_PER_DAY", "300"))  # backstop for the shared API keys
MAX_CHATS = 20
MAX_MESSAGE_CHARS = 1000
HISTORY_MESSAGES = 8


class QuotaError(Exception):
    pass


class ProviderUnavailable(Exception):
    pass


# ---------------------------------------------------------------- limits

def quota(user_id: int, admin: bool) -> dict:
    if admin:
        return {"unlimited": True}
    used = fetch_one("SELECT COUNT(*) AS n, COALESCE(SUM(tokens), 0) AS tokens FROM ai_usage "
                     "WHERE user_id = %s AND created_at > NOW() - INTERVAL 1 DAY", (user_id,))
    return {"unlimited": False, "limit": PROMPTS_PER_DAY, "left": max(0, PROMPTS_PER_DAY - used["n"]),
            "tokens_left": max(0, TOKENS_PER_DAY - int(used["tokens"]))}


def _reserve(user_id: int) -> int:
    """Count the prompt before calling the model, so parallel requests cannot slip past the limit."""
    usage_id, _ = execute("INSERT INTO ai_usage (user_id) VALUES (%s)", (user_id,))
    mine = fetch_one("SELECT COUNT(*) AS n, COALESCE(SUM(tokens), 0) AS tokens FROM ai_usage "
                     "WHERE user_id = %s AND created_at > NOW() - INTERVAL 1 DAY", (user_id,))
    everyone = fetch_one("SELECT COUNT(*) AS n FROM ai_usage WHERE created_at > NOW() - INTERVAL 1 DAY")
    error = None
    if mine["n"] > PROMPTS_PER_DAY:
        error = f"You've used your {PROMPTS_PER_DAY} free prompts for today. They reset 24 hours after you use them."
    elif int(mine["tokens"]) >= TOKENS_PER_DAY:
        error = "You've used today's AI allowance. Try again tomorrow."
    elif everyone["n"] > GLOBAL_PROMPTS_PER_DAY:
        error = "The demo has hit its daily limit. Please try again tomorrow."
    if error:
        execute("DELETE FROM ai_usage WHERE id = %s", (usage_id,))
        raise QuotaError(error)
    return usage_id


# ---------------------------------------------------------------- chats

def _owned(chat_id: str, user_id: int) -> bool:
    return fetch_one("SELECT chat_id FROM chats WHERE chat_id = %s AND user_id = %s", (chat_id, user_id)) is not None


def create_chat(user_id: int) -> str:
    if fetch_one("SELECT COUNT(*) AS n FROM chats WHERE user_id = %s", (user_id,))["n"] >= MAX_CHATS:
        raise QuotaError(f"You can keep up to {MAX_CHATS} chats. Delete one to start another.")
    cnx = get_connection()
    try:
        cur = cnx.cursor()
        chat_id = cur.callproc("sp_create_chat", [user_id, ""])[1]  # second argument is the OUT parameter
        cnx.commit()
        return chat_id
    finally:
        cnx.close()


def list_chats(user_id: int):
    return fetch_all("SELECT chat_id, chat_name, created_at, updated_at FROM chats "
                     "WHERE user_id = %s ORDER BY updated_at DESC", (user_id,))


def get_messages(chat_id: str, user_id: int):
    if not _owned(chat_id, user_id):
        raise LookupError("Chat not found")
    return fetch_all("SELECT message_id, role, content, created_at FROM chat_messages "
                     "WHERE chat_id = %s AND role <> 'system' ORDER BY message_id", (chat_id,))


def delete_chat(chat_id: str, user_id: int) -> bool:
    return execute("DELETE FROM chats WHERE chat_id = %s AND user_id = %s", (chat_id, user_id))[1] > 0


def rename_chat(chat_id: str, user_id: int, name: str) -> bool:
    return execute("UPDATE chats SET chat_name = %s WHERE chat_id = %s AND user_id = %s",
                   (name.strip()[:100] or "Health Chat", chat_id, user_id))[1] > 0


def _add_message(chat_id: str, role: str, content: str):
    cnx = get_connection()
    try:
        cur = cnx.cursor()
        cur.callproc("sp_add_message", [chat_id, role, content])
        cnx.commit()
    finally:
        cnx.close()


def send_message(chat_id: str, user: dict, text: str, provider: str) -> dict:
    """Ask the agent. `user` is {"id", "admin"}. Admins skip the limits and use their own API keys."""
    if provider not in agent.PROVIDERS:
        raise ValueError("Unknown AI provider")
    key = agent.api_key(provider, user["admin"])
    if not key:
        raise ProviderUnavailable(f"{agent.PROVIDERS[provider]['label']} isn't configured on this server")
    text = text.replace("```", "").strip()[:MAX_MESSAGE_CHARS]
    if not text:
        raise ValueError("Message is empty")
    previous = get_messages(chat_id, user["id"])  # also checks ownership

    usage_id = None if user["admin"] else _reserve(user["id"])
    try:
        history = [{"role": m["role"], "content": re.sub(r"```chart.*?```", "[chart shown]", m["content"], flags=re.S)}
                   for m in previous[-HISTORY_MESSAGES:]]
        result = agent.run(provider, key, user["id"], history + [{"role": "user", "content": text}])
    except Exception:
        if usage_id:  # the model never answered, so it doesn't count
            execute("DELETE FROM ai_usage WHERE id = %s", (usage_id,))
        raise
    if usage_id:
        execute("UPDATE ai_usage SET tokens = %s WHERE id = %s", (result["tokens"], usage_id))
    _add_message(chat_id, "user", text)
    _add_message(chat_id, "assistant", result["text"])
    return {"response": result["text"], "steps": result["steps"], "quota": quota(user["id"], user["admin"])}
