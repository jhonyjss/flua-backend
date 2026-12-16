"""Content integrity for the private set of questions, independently of randomness."""
from collections import Counter
from typing import get_args

from app.schemas.battles import Level
from app.services.battle_catalog import catalog
from app.services.battles import _sentence_key


def test_bank_has_unique_sentences_and_well_formed_options():
    seen = set()
    for level in get_args(Level):
        items = catalog()[level]
        counts = Counter(q["category"] for q in items)
        assert counts["grammar"] >= 303 and counts["vocabulary"] >= 303
        for q in items:
            fields = [q["prompt"], q["sentence"], q["explanation"], *q["options"]]
            assert all(text and text == text.strip() and not set("{}|") & set(text) for text in fields), q
            assert len(q["options"]) == len({o.casefold() for o in q["options"]}) == 3, q
            assert q["correct"] in range(3)
            # The original café exchange asks for a reply instead of filling a blank.
            if q["sentence"] != "Here’s your order!":
                assert q["sentence"].count("___") == 1, q
                completed = q["sentence"].replace("___", q["options"][q["correct"]])
                assert "  " not in completed and " ." not in completed, completed
            key = _sentence_key(q["sentence"])
            assert key not in seen, (level, q["sentence"])
            seen.add(key)
