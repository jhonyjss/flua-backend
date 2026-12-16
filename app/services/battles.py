"""Authenticated async battles. The SQL RPC owns admission, visibility and settlement."""
import re
import unicodedata
from functools import cache
from hashlib import sha256
from secrets import SystemRandom
from typing import get_args

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, ValidationError

from app.schemas.battles import Battle, Category, Level, Reveal
from app.services import supabase_admin as db
from app.services.battle_catalog import catalog

_random = SystemRandom()
_ERRORS = {
    "battle_unavailable": 404,
    "battle_expired": 410,
    "battle_active": 409,
    "battle_repeat": 409,
    "battle_exhausted": 409,
    "level_mismatch": 409,
    "level_required": 403,
    "daily_limit": 409,
    "battle_forbidden": 403,
    "invalid_round": 409,
}


class _History(BaseModel):
    level: Level
    used: set[str]


def _sentence_key(sentence: str) -> str:
    """Mirror battle_private.sentence_key, including its locale-neutral ASCII alphabet."""
    text = unicodedata.normalize("NFKC", sentence)
    canonical = re.sub("[^a-zA-Z0-9]+", " ", text).strip().lower()
    if not canonical:
        raise ValueError("Empty battle sentence")
    return sha256(canonical.encode("utf-8")).hexdigest()


@cache
def _questions(level: Level) -> dict[str, dict[str, dict]]:
    pools = {category: {} for category in get_args(Category)}
    for row in catalog()[level]:
        item = Reveal.model_validate({**row, "round": 1, "mine": 0, "theirs": 0})
        pools[item.category][_sentence_key(item.sentence)] = item.model_dump(exclude={"mine", "theirs", "round"})
    return pools


def _pick(pool: dict[str, dict], eligible: set[str], protect: set[str]) -> set[str]:
    """Prefer different teaching goals without sacrificing a playable 3+3 deck."""
    selected: set[str] = set()
    topics: set[str] = set()
    for _ in range(3):
        remaining = eligible - selected
        # The same sentence might occur in both categories. Leave three for
        # the second draw even if it means repeating a grammar goal.
        if len(protect - selected) <= 3:
            remaining -= protect
        groups: dict[str, list[str]] = {}
        for key in remaining:
            q = pool[key]
            topic = q["explanation"] if q["category"] == "grammar" else q["options"][q["correct"]]
            groups.setdefault(topic.strip().casefold(), []).append(key)
        topic = _random.choice(tuple((groups.keys() - topics) or groups))
        topics.add(topic)
        selected.add(_random.choice(groups[topic]))
    return selected


def _draw(pools: dict[str, dict[str, dict]], used: set[str]) -> list[dict] | None:
    """Return a fresh 3+3 deck, or no proposal. SQL can still resume or pair."""
    grammar = pools["grammar"].keys() - used
    vocabulary = pools["vocabulary"].keys() - used
    if min(len(grammar), len(vocabulary)) < 3 or len(grammar | vocabulary) < 6:
        return None
    grammar_keys = _pick(pools["grammar"], grammar, vocabulary)
    vocab_keys = _pick(pools["vocabulary"], vocabulary - grammar_keys, set())
    items = [pools["grammar"][key] for key in grammar_keys] + [pools["vocabulary"][key] for key in vocab_keys]
    _random.shuffle(items)
    questions = []
    for item in items:
        order = _random.sample(range(3), 3)
        questions.append({
            **item,
            "options": [item["options"][idx] for idx in order],
            "correct": order.index(item["correct"]),
        })
    return questions


async def _rpc(user_id: str, action: str, payload: dict) -> dict:
    try:
        data = await db.rpc("communication_battle", {
            "p_user_id": user_id,
            "p_action": action,
            "p_payload": payload,
        })
    except (HTTPException, httpx.HTTPError, ValueError):
        # The service-role client may include database details in exceptions.
        raise HTTPException(503, {"code": "battle_service_unavailable"}) from None
    if not isinstance(data, dict):
        raise HTTPException(502, {"code": "battle_service_unavailable"})
    code = data.get("error")
    if isinstance(code, str) and code in _ERRORS:
        raise HTTPException(_ERRORS[code], {"code": code})
    return data


async def run[T: BaseModel](user_id: str, action: str, model: type[T] = Battle, **params) -> T:
    """No client-selected CEFR, history or questions. Only a trusted find samples a deck."""
    try:
        if action == "find":
            history = _History.model_validate(await _rpc(user_id, "history", {}))
            deck = _draw(_questions(history.level), history.used)
            # Even after exhaustion the student must be able to resume an open
            # battle. The write RPC checks all six reservations under lock.
            params["decks"] = {history.level: deck} if deck else {}
        return model.model_validate(await _rpc(user_id, action, params))
    except ValidationError:
        raise HTTPException(502, {"code": "battle_service_unavailable"}) from None
    except (ValueError, KeyError, OSError):
        raise HTTPException(503, {"code": "battle_service_unavailable"}) from None
