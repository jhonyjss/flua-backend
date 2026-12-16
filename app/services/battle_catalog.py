"""Build the private battle bank from original items and compatible sets of examples."""
import json
from functools import cache
from pathlib import Path

_DATA = Path(__file__).resolve().parent.parent / "data"


def _read(name: str) -> dict:
    return json.loads((_DATA / f"battle_{name}.json").read_text(encoding="utf-8"))


def _grammar(section: dict):
    # An action can be used with each construction in its own CEFR group.
    for action in section["verbs"]:
        forms = dict(zip(("v", "s", "d", "g", "p", "obj"), action.split("|"), strict=True))
        for frame in section["frames"]:
            sentence, answer, alt1, alt2, prompt, explanation = frame.format(**forms).split("|")
            yield {
                "category": "grammar", "prompt": prompt, "sentence": sentence,
                "options": [answer, alt1, alt2], "correct": 0, "explanation": explanation,
            }


def _vocabulary(groups: list[dict]):
    # Each frame uses every term as a context clue exactly once. Rotate the target
    # independently to practise a different pair on each encounter with a frame.
    for group in groups:
        words = list(group["words"])
        for offset, frame in enumerate(group["frames"], start=1):
            for i, hint in enumerate(words):
                answer = words[(i + offset) % len(words)]
                meaning = group["words"][answer]
                others = [word for word in words if word not in (hint, answer)]
                first = (i + offset) % len(others)
                yield {
                    "category": "vocabulary",
                    "prompt": f'Complete com a expressão que significa “{meaning}”.',
                    "sentence": frame.format(hint=hint),
                    "options": [answer, others[first], others[(first + 1) % len(others)]],
                    "correct": 0,
                    "explanation": (f'“{answer}” significa “{meaning}”. '
                                    f'Na mesma frase, “{hint}” significa “{group["words"][hint]}”.'),
                }


@cache
def catalog() -> dict[str, list[dict]]:
    bank = _read("questions")
    for size in ("basic", "advanced"):
        for level, section in _read(f"grammar_{size}").items():
            bank[level].extend(_grammar(section))
        for level, groups in _read(f"vocabulary_{size}").items():
            bank[level].extend(_vocabulary(groups))
    return bank
