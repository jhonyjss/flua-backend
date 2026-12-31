"""The Plantão's shared builders serve three courses. A change made for Spanish must not touch the English and the
Portuguese prompts: they only change on purpose, after `python -m evals.flua run`. Update the hash in that change."""
import hashlib
from itertools import product

from app.services import plantao, plantao_assessment
from app.services.gemini_live import PLANTAO_VOICE_NOTES
from app.services.tutor_instructions import build_plantao_instructions

MODES = ("free", "teacher", "intensive", "review")
LEVELS = ("starting", "basic", "intermediate", "advanced")
SUMMARY = [{"topic": "Viagem", "language": "en", "level": "basic", "summary": {
    "topics": ["hotel"], "reached": "Reservou o hotel.", "nextTopics": ["trem"], "recurringErrors": []}}]


def _texts(target):
    for language, level, mode, summaries in product(("en", "pt"), LEVELS, MODES, ([], SUMMARY)):
        yield build_plantao_instructions(topic="Viagem", language=language, level=level, student_name="Ana",
                                         summaries=summaries, correction_mode=mode, target=target)
    yield from (PLANTAO_VOICE_NOTES[target][language] for language in ("en", "pt"))
    yield plantao._SUMMARIES[target]
    yield plantao._ASSESS_ONLY[target]
    yield from (plantao_assessment.instructions(mode, target) for mode in MODES)


def test_the_english_and_portuguese_prompts_are_the_ones_last_evaluated():
    found = {target: hashlib.sha256("\0".join(_texts(target)).encode()).hexdigest()[:16] for target in ("en", "pt")}
    assert found == {"en": "ccc4990db4bbb2c1", "pt": "06e42662964b7f79"}
