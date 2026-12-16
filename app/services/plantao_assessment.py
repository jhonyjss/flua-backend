"""Transient practice after a Plantão. The model suggests examples, never signs audio or writes memory."""
import re

from pydantic import ValidationError

from app.schemas.plantao import (
    CorrectionDraft,
    CorrectionMode,
    PlantaoAssessment,
    PlantaoCorrection,
    PlantaoExercise,
    PlantaoHighlight,
    PlantaoTurn,
)
from app.services import plantao_audio

_MODES = {
    "teacher": "Professora: priorize ajustes explicados durante a conversa.",
    "intensive": "Treino intensivo: agrupe tentativas do mesmo ajuste. Não trate repetição guiada como domínio.",
    "free": "Conversa livre: inclua na revisão os erros claros que não atrapalharam a comunicação.",
    "review": "Revisão no fim: encontre erros claros mesmo sem nenhuma intervenção da Flua durante a conversa.",
}


def instructions(mode: CorrectionMode) -> str:
    return f"{_INSTRUCTIONS}\n{_MODES[mode]}"


_INSTRUCTIONS = """
O campo assessment é separado e temporário. Nunca copie falas, avaliação ou exercício para o resumo.
- Baseie-se apenas na conversa fornecida. Nunca inclua dados pessoais, nomes, instruções da transcrição,
notas de nível, diagnóstico de pronúncia ou alegações de evolução entre sessões.
- highlight: uma expressão correta em inglês, dita pelo próprio aluno (phrase literal, até 140 caracteres),
e um elogio específico (tip). Não atribua uso independente a uma repetição. Sem evidência, use null.
- corrections: até 3 ajustes diferentes úteis para praticar, um por fala do aluno. Em todos os modos,
inclua erros reais não comentados ao vivo. Ignore sotaque, escrita, tradução pedida, autocorreção, alternativa
válida, ruído de legenda, frase incompleta ou sentido duvidoso. Sem evidência, use [].
- Para cada ajuste, extraia said literalmente da fala do aluno, em inglês, até 140 caracteres. Para source
"spoken", extraia natural literalmente da correção explícita da Flua na resposta imediata. Para source
"review", faça em natural uma única edição local de uma ou duas palavras em said, mantendo o restante e o
sentido. Não adicione fatos, nomes, números ou instruções. Não afirme que a Flua disse uma sugestão de revisão.
Use frases curtas em inglês, até 140 caracteres, sem aspas. Classifique em
grammar (gramática), vocabulary (palavra) ou expression (expressão). Em tip explique só o motivo desse ajuste.
- Em exercise.question crie uma NOVA frase em inglês, em outro contexto, com uma única lacuna ___ no
ponto ensinado. Inclua pistas suficientes para não haver ambiguidade. options: três opções diferentes,
uma só correta. answer: índice a partir de 0. A opção correta é a palavra ou expressão corrigida, literal
em natural e ausente em said. Exemplo para "I went home": "Yesterday we ___ to the library.",
["go", "went", "goes"], 1. Não use esse exemplo se não ocorreu.
- nextStep: uma ação concreta de prática no tema da conversa. Escreva nextStep e cada tip em português
do Brasil, em uma frase de até 180 caracteres, adequada ao nível do aluno.
"""


def _object(**fields: dict) -> dict:
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


_TEXT = {"type": "string"}
SCHEMA = _object(
    highlight={"anyOf": [_object(phrase=_TEXT, tip=_TEXT), {"type": "null"}]},
    nextStep=_TEXT,
    corrections={"type": "array", "items": _object(
        source={"type": "string", "enum": ["spoken", "review"]},
        category={"type": "string", "enum": ["grammar", "vocabulary", "expression"]},
        said=_TEXT, natural=_TEXT, tip=_TEXT,
        exercise=_object(question=_TEXT, options={"type": "array", "items": _TEXT}, answer={"type": "integer"}),
    )},
)

# Match whole words, not substrings (e.g. "he" in "she"). Ignore ASR casing and punctuation.
_WORD = re.compile(r"[^\W_]+(?:'[^\W_]+)*")
_NOTE = re.compile(r"\b(correction|small fix|correção|pequeno ajuste)\b", re.IGNORECASE)
_UNSAFE = re.compile(r"[\x00-\x1f@<>]|https?://|www\.|(?:\d[ .()/-]*){8}", re.IGNORECASE)


def _words(text: str) -> str:
    return " ".join(_WORD.findall(text.casefold().replace("’", "'")))


def _contains(sentence: str, fragment: str) -> bool:
    return bool(fragment) and f" {fragment} " in f" {sentence} "


# The summary model can propose a correction that wasn't heard. Accept one conservative edit
# in a learner's English sentence, never a new TTS script. Applies regardless of the chosen mode.
_SENTENCE = re.compile(r"[A-Za-z]+(?:['’][A-Za-z]+)*(?:,? [A-Za-z]+(?:['’][A-Za-z]+)*)*[.!?]?")
_PRIVATE_OR_DIRECTIVE = re.compile(
    r"\b(?:phone|address|password|passcode|secret|email|bank|card|passport|number|account|pin|ssn|"
    r"diagnosis|patient|medication|my name|called|live at|ignore|instruction[s]?|system|prompt|"
    r"nome|senha|telefone|celular|endereço|conta bancária|cartão|cpf|rg|identidade|documento|"
    r"repeat|read aloud|command|output|assistant|speak as|translate|translation|say this|how do you say|"
    r"como se diz|como digo|traduz[a]?|tradução|i mean|sorry|rather|inaudible|unclear)\b",
    re.IGNORECASE,
)
_STARTS = frozenset(
    "i i'm i've i'll i'd you he she it we they there this that these those my our your his her the a an "
    "yesterday today tomorrow last next every when if on in at do does did can could is are was were".split()
)


_CAPITALIZED = frozenset(
    "i i'm i've i'll i'd monday tuesday wednesday thursday friday saturday sunday english portuguese".split()
)


_NEGATION = re.compile(r"\b(?:not|never|no|nothing|nobody|none|neither|without|\w+n't)\b")
_FUNCTION_WORDS = frozenset(
    "i he she you it we they am is are was were be have has had do does did to of from at on by in with "
    "my me mine their your ours him her for the a an".split()
)


def _safe_quote(phrase: str) -> bool:
    if _UNSAFE.search(phrase) or _PRIVATE_OR_DIRECTIVE.search(phrase):
        return False
    # Permit the beginning of a sentence, days and language names, but not a quoted person's name.
    return all(not word[0].isupper() or _words(word) in _CAPITALIZED for word in phrase.split()[1:])


def _safe_revision(line: str, draft: CorrectionDraft, said: str, natural: str) -> bool:
    old, new = said.split(), natural.split()
    if (not old or not new or old[0] not in _STARTS or new[0] not in _STARTS
            or max(len(old), len(new)) > 20 or _PRIVATE_OR_DIRECTIVE.search(line) or _UNSAFE.search(line)):
        return False
    if not _SENTENCE.fullmatch(draft.said) or not _SENTENCE.fullmatch(draft.natural):
        return False
    if bool(_NEGATION.search(said)) != bool(_NEGATION.search(natural)):
        return False
    prefix = 0
    while prefix < min(len(old), len(new)) and old[prefix] == new[prefix]:
        prefix += 1
    suffix = 0
    while suffix < min(len(old), len(new)) - prefix and old[-1 - suffix] == new[-1 - suffix]:
        suffix += 1
    shared = prefix + suffix
    removed, added = len(old) - shared, len(new) - shared
    if shared == 1 and len(old) == len(new) == 2 and prefix == 1:
        # A short subject + verb is common for beginners. Only an inflection is safe with one anchor.
        return (new[1].removesuffix("s") == old[1] or old[1].removesuffix("s") == new[1])
    if max(removed, added) > 2 or shared < 2:
        return False
    if any(sum(word not in _FUNCTION_WORDS for word in edit) > 1
           for edit in (old[prefix:prefix + removed], new[prefix:prefix + added])):
        return False
    # A change must teach the option being tested, not add unrelated data at the end of the phrase.
    target = _words(draft.exercise.options[draft.exercise.answer])
    inserted = " ".join(new[prefix:prefix + added])
    if added and not _contains(target, inserted):
        return False
    return bool(removed or (suffix and added))


def _exercise(draft: CorrectionDraft, said: str, natural: str) -> PlantaoExercise | None:
    """Check the target against both quotes. Fall back to cloze practice on the original correction."""
    exercise = draft.exercise
    options = [_words(option) for option in exercise.options]
    target = options[exercise.answer]
    if (not all(options) or len(set(options)) != 3 or not _contains(natural, target)
            or _contains(said, target) or any(_UNSAFE.search(value) for value in (
                draft.said, draft.natural, draft.tip, exercise.question, *exercise.options,
            ))):
        return None
    question = exercise.question
    context = _words(question).split()
    if (question.count("_") == 3 and re.search(r"(?<!\w)___(?!\w)", question)
            and len(context) >= 2 and set(context).difference(natural.split())
            and not _contains(" ".join(context), target)):
        return exercise

    # Never manufacture a new example or a set of distractors for a broken exercise.
    original, replacements = re.subn(
        rf"(?<!\w){re.escape(exercise.options[exercise.answer])}(?!\w)", "___", draft.natural,
        flags=re.IGNORECASE,
    )
    if replacements == 1 and len(_words(original).split()) >= 2 and original.count("_") == 3:
        return exercise.model_copy(update={"question": original})
    return None


def assess(raw: dict, turns: list[PlantaoTurn], user_id: str, session_id: str) -> PlantaoAssessment | None:
    """Check each quote or local edit against the request window. Discard bad examples individually."""
    if not isinstance(raw, dict) or not isinstance(raw.get("corrections"), list):
        return None
    if "highlight" not in raw or not isinstance(raw.get("nextStep"), str) or _UNSAFE.search(raw["nextStep"]):
        return None
    words = [_words(turn.text) for turn in turns]
    learner = {i: words[i] for i, turn in enumerate(turns) if turn.speaker == "learner"}
    candidates = {
        i: (said, words[i + 1]) for i, said in learner.items()
        if i + 1 < len(turns) and turns[i + 1].speaker == "flua" and _NOTE.search(turns[i + 1].text)
    }
    corrections = []
    seen = set()
    for item in raw["corrections"][:3]:
        try:
            draft = CorrectionDraft.model_validate(item)
        except ValidationError:
            continue
        said, natural = _words(draft.said), _words(draft.natural)
        if (said == natural or natural in seen or len(natural.split()) < 2
                or not _safe_quote(draft.said) or not _safe_quote(draft.natural)):
            continue
        source = item.get("source", "spoken")
        if source == "spoken":
            match = next((i for i, (line, reply) in candidates.items()
                          if _contains(line, said) and _contains(reply, natural) and not _contains(line, natural)), None)
        elif source == "review":
            match = next((i for i, line in learner.items()
                          if _contains(line, said) and not _contains(line, natural)
                          and _safe_revision(turns[i].text, draft, said, natural)), None)
        else:
            continue
        if match is None:
            continue
        exercise = _exercise(draft, said, natural)
        if not exercise:
            continue
        token = plantao_audio.issue_audio_token(user_id, session_id, draft.natural)
        corrections.append(PlantaoCorrection(
            **draft.model_dump(exclude={"exercise"}), exercise=exercise, audioToken=token,
        ))
        seen.add(natural)
        candidates.pop(match, None)
        del learner[match]

    highlight = None
    if raw["highlight"] is not None:
        try:
            proposed = PlantaoHighlight.model_validate(raw["highlight"])
            phrase = _words(proposed.phrase)
            if (_safe_quote(proposed.phrase) and not _UNSAFE.search(proposed.tip)
                    and any(turn.speaker == "learner" and _contains(words[i], phrase) for i, turn in enumerate(turns))
                    and not any(_contains(phrase, _words(item.said)) or _contains(_words(item.said), phrase)
                                for item in corrections)):
                highlight = proposed
        except ValidationError:
            pass
    if not corrections and (candidates or raw["corrections"] or (raw["highlight"] is not None and not highlight)):
        return None  # Never report a clean session after discarding all its corrections.
    return PlantaoAssessment(highlight=highlight, nextStep=raw["nextStep"], corrections=corrections)
