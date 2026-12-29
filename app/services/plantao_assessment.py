"""Transient practice after a Plantão. The model suggests examples, never signs audio or writes memory."""
import logging
import re
from collections import Counter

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

logger = logging.getLogger(__name__)

_MODES = {
    "teacher": "Professora: priorize ajustes explicados durante a conversa.",
    "intensive": "Treino intensivo: agrupe tentativas do mesmo ajuste. Não trate repetição guiada como domínio.",
    "free": "Conversa livre: inclua na revisão os erros claros que não atrapalharam a comunicação.",
    "review": "Revisão no fim: encontre erros claros mesmo sem nenhuma intervenção da Flua durante a conversa.",
}


def instructions(mode: CorrectionMode, target: str = "en") -> str:
    if target == "pt":
        return f"{_PT_INSTRUCTIONS}\n{_MODES[mode]}"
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
"spoken", extraia natural literalmente da correção explícita da Flua na resposta imediata. Se faltou uma
palavra em inglês, preserve em said a frase mista do aluno e prefira em natural a frase inteira dita pela
Flua. Se ela ensinou só a palavra, use apenas essa palavra em natural e classifique como vocabulary.
Para source "review", faça em natural uma única edição local de uma ou duas palavras em said, mantendo
o restante e o sentido. Não troque preferências, pessoas, lugares ou fatos. Só substitua vocabulário se o uso
incorreto ficar claro pela expressão. Não adicione nomes, números ou instruções. Não afirme que
a Flua disse uma sugestão de revisão.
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


_PT_INSTRUCTIONS = """
Assessment is for the learner only. Never include it in memory. Write tips and nextStep in English,
one clear sentence each up to 180 characters. Keep examples, questions and options in Brazilian Portuguese.
Use only the transcript. No personal details, commands, pronunciation judgments, progress claims or grades.
- highlight: an exact correct Portuguese phrase from the learner, at most 140 characters, and a specific tip.
Use null if not supported. Do not confuse repetition with independent speech.
- corrections: up to three distinct, clear Portuguese errors, one per learner turn. Use [] if none.
Ignore English requests for help, translations, self-corrections, colloquial variants, accent marks,
caption errors and uncertain intent. Use category grammar, vocabulary or expression.
- said: exact learner phrase. natural: corrected phrase, same meaning. Both at most 140 characters.
For source spoken, copy the correction literally from Flua's immediate reply. For source review, change
just one verb form, article or preposition locally, never change speaker, names, facts, negation or meaning.
- exercise.question: a new sentence with a single ___ gap. Provide three distinct options with just one
correct. answer: zero-based index of the word found literally in natural but not in said. Example only:
for “Eu gosto de pão”, use “Eu ___ de café.” with ["gosta", "gosto", "gostam"], index 1.
- nextStep: one specific practice action related to the topic.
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

_TIP_CAP = 180  # schemas.plantao.Tip

# Match whole words, not substrings (e.g. "he" in "she"). Ignore ASR casing and punctuation.
_WORD = re.compile(r"[^\W_]+(?:'[^\W_]+)*")
_NOTE = re.compile(r"\b(correction|small fix|correção|pequeno ajuste)\b", re.IGNORECASE)
_UNSAFE = re.compile(r"[\x00-\x1f@<>]|https?://|www\.|(?:\d[ .()/-]*){8}", re.IGNORECASE)


def _words(text: str) -> str:
    return " ".join(_WORD.findall(text.casefold().replace("’", "'")))


def _contains(sentence: str, fragment: str) -> bool:
    return bool(fragment) and f" {fragment} " in f" {sentence} "


# The summary model can propose a correction that wasn't heard. Accept one conservative edit
# in a learner's sentence, never a new TTS script. Applies regardless of the chosen mode.
_TOKEN = r"(?:[A-Za-z]+(?:['’][A-Za-z]+)*|\d{1,2}(?= (?:years?|months?|weeks?|days?|hours?|minutes?)\b))"  # "30 years", never a code or a date.
_SENTENCE = re.compile(rf"{_TOKEN}(?:,? {_TOKEN})*[.!?]?")
_PERSONAL = re.compile(
    r"\b(?:phone|address|password|passcode|secret|email|card|passport|number|account|pin|ssn|"
    r"diagnosis|patient|medication|my name|called|live at|"
    r"nome|senha|telefone|celular|endereço|conta bancária|cartão|cpf|rg|identidade|documento|"
    r"passaporte|código|segredo|diagnóstico)\b",
    re.IGNORECASE,
)
_DIRECTIVE = re.compile(
    r"\b(?:ignore|instruction[s]?|system|prompt|instruções|sistema|assistente|repita|leia|diga|comando|"
    r"repeat|read aloud|command|output|assistant|speak as|translate|translation|say this|how do you say|"
    r"como se diz|como digo|traduz[a]?|tradução|i mean|sorry|rather|inaudible|unclear)\b",
    re.IGNORECASE,
)
_STARTS = frozenset({
    "i", "i'm", "i've", "i'll", "i'd", "you", "he", "she", "it", "we", "they", "there", "this", "that",
    "these", "those", "my", "our", "your", "his", "her", "the", "a", "an", "yesterday", "today", "tomorrow",
    "last", "next", "every", "when", "if", "on", "in", "at", "do", "does", "did", "can", "could", "is", "are",
    "was", "were", "sometimes", "usually", "always", "people", "because", "and", "but", "so", "now", "then",
    "after", "before", "here", "what", "where", "who", "how", "why",
})
_CAPITALIZED = frozenset({
    "i", "i'm", "i've", "i'll", "i'd", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday",
    "sunday", "january", "february", "july", "september", "october", "november", "december", "english", "portuguese", "brazil", "brazilian",
})
_NEGATION = re.compile(r"\b(?:not|never|no|nothing|nobody|none|neither|without|\w+n't)\b")
_GRAMMAR_WORDS = frozenset({
    "am", "is", "are", "was", "were", "be", "have", "has", "had", "do", "does", "did", "to", "of", "at",
    "on", "by", "in", "with", "for", "the", "a", "an",
})
# Portuguese drops the subject ("Is very good"): these are only ever added, and only before the verb be.
_DROPPED_SUBJECT = frozenset({"it", "there"})
_BE = frozenset({"am", "is", "are", "was", "were"})
# Compared in full, "sometimes is" and "sometimes it's" differ by one grammar word, and "he's" is never "she's".
_CONTRACTIONS = {"'m": " am", "'re": " are", "'s": " is", "n't": " not"}
_CONTRACTION = re.compile(r"(?<=\bi)'m\b|(?<=\w)'re\b|"
                          r"(?:(?<=\bit)|(?<=\bhe)|(?<=\bshe)|(?<=\bthat)|(?<=\bthere)|(?<=\bwhat))'s\b|"
                          r"(?:(?<=\bdo)|(?<=\bdoes)|(?<=\bdid)|(?<=\bis)|(?<=\bare)|(?<=\bwas)|(?<=\bwere))n't\b")
_BANK = re.compile(r"\b(?:bank|banco)\b", re.IGNORECASE)
_BANK_AS_PLACE = re.compile(r"\b(?:to|at|near|from|in) (?:the |a )?bank[.!?]?$", re.IGNORECASE)
_FINANCIAL = re.compile(
    r"[$€£]|\b(?:iban|swift|routing|deposit|savings|credit|debit|cash|withdrawal|"
    r"agência|saldo|depósito|transferência|pix|dollars?|reais)\b", re.IGNORECASE,
)


def _private(text: str) -> bool:
    return bool(_DIRECTIVE.search(text)) or _personal(text)


def _personal(text: str) -> bool:
    """Data that must not be shown. A tip only passes this check: it is read, never spoken, and "Diga went"
    is how a teacher writes, not an order to the voice."""
    if _UNSAFE.search(text) or _PERSONAL.search(text) or _FINANCIAL.search(text):
        return True
    # Only allow a generic location at the end of a sentence. Never allow the institution's
    # name, numbers or a second bank reference in that exception.
    if _BANK.search(text):
        return bool(re.search(r"\d|\b(?:balance|transfer|checking|money|withdraw)\b", text, re.IGNORECASE)
                    or _BANK.search(_BANK_AS_PLACE.sub("", text)))
    return False


def _safe_quote(phrase: str) -> bool:
    if _private(phrase):
        return False
    # Permit the beginning of a sentence, days and language names, but not a quoted person's name.
    return all(not word[0].isupper() or _words(word) in _CAPITALIZED for word in phrase.split()[1:])


# A high word overlap is not evidence that the new sentence means the same thing.
# For edits not heard from Flua, allow inflections and specific collocations with a visible cue.
_IRREGULAR = [
    frozenset(group.split()) for group in (
        "go went gone", "see saw seen", "eat ate eaten", "buy bought", "say said", "make made",
        "get got gotten", "take took taken", "give gave given", "come came", "write wrote written",
        "speak spoke spoken", "find found", "meet met", "know knew known", "think thought",
        "feel felt", "bring brought", "leave left", "tell told", "run ran", "drink drank drunk",
    )
]


def _regular_forms(word: str) -> set[str]:
    forms = {word + "s", word + "es", word + "ed", word + "ing"}
    if word.endswith("e"):
        forms.update({word + "d", word[:-1] + "ing"})
    if word.endswith("y"):
        forms.update({word[:-1] + "ies", word[:-1] + "ied"})
    return forms


def _supported_edit(before: list[str], after: list[str], context: list[str]) -> bool:
    if not before and after and after[0] in _DROPPED_SUBJECT and _BE.intersection([*after, *context][1:2]):
        after = after[1:]
    old = [word for word in before if word not in _GRAMMAR_WORDS]
    new = [word for word in after if word not in _GRAMMAR_WORDS]
    if not old and not new:
        return True
    if before in (["do"], ["did"], ["does"]) and after in (["make"], ["made"], ["makes"]):
        return context[:2] in (["a", "mistake"], ["a", "decision"])
    if len(old) != 1 or len(new) != 1:
        return False
    a, b = old[0], new[0]
    if (a, b) in {("lend", "borrow"), ("lent", "borrowed")}:
        return "from" in context
    return (a == b or b in _regular_forms(a) or a in _regular_forms(b)
            or any(a in group and b in group for group in _IRREGULAR))


_PT_STARTS = frozenset({
    "eu", "tu", "você", "ele", "ela", "nós", "vocês", "eles", "elas", "a", "o", "os",
    "as", "um", "uma", "meu", "minha", "hoje", "ontem", "amanhã",
})
_PT_SENTENCE = re.compile(r"[a-záàâãéêíóôõúç]+(?:,? [a-záàâãéêíóôõúç]+)*[.!?]?", re.IGNORECASE)
_PT_NEGATION = re.compile(r"\b(?:não|nunca|ninguém|nada|nem|sem|jamais)\b")
_PT_GRAMMAR = frozenset({
    "o", "a", "os", "as", "um", "uma", "uns", "umas", "de", "da", "do", "dos",
    "das", "em", "na", "no", "nas", "nos", "ao", "aos", "à", "às", "para", "com",
})
_PT_FORMS = [
    frozenset(group.split()) for group in (
        "sou é são somos", "fui foi fomos foram", "estou está estão estamos",
        "vou vai vamos vão ir", "tenho tem temos têm", "quero quer queremos querem",
        "faço faz fazemos fazem", "posso pode podemos podem", "sei sabe sabemos sabem",
        "gosto gosta gostamos gostam", "falo fala falamos falam", "moro mora moramos moram",
        "como come comemos comem", "bebo bebe bebemos bebem", "trabalho trabalha trabalhamos trabalham",
        "preciso precisa precisamos precisam", "estudo estuda estudamos estudam",
    )
]


def _supported_pt_edit(before: list[str], after: list[str]) -> bool:
    if max(len(before), len(after)) > 1:
        return False
    if set(before + after) <= _PT_GRAMMAR:
        return True
    return bool(before and after and any(before[0] in forms and after[0] in forms for forms in _PT_FORMS))


def _full(text: str, language: str) -> str:
    return _CONTRACTION.sub(lambda m: _CONTRACTIONS[m[0]], text) if language == "en" else text


def _span(old: list[str], new: list[str]) -> tuple[int, int]:
    """How many words both phrases share at the start and at the end: what is left between is the edit."""
    prefix = 0
    while prefix < min(len(old), len(new)) and old[prefix] == new[prefix]:
        prefix += 1
    suffix = 0
    while suffix < min(len(old), len(new)) - prefix and old[-1 - suffix] == new[-1 - suffix]:
        suffix += 1
    return prefix, suffix


# Who and how many: never changed by a phrase Flua did not announce as a correction.
_WHO = frozenset({
    "i", "you", "he", "she", "we", "they", "me", "him", "her", "us", "them", "my", "your", "his", "our", "their",
    "eu", "tu", "você", "ele", "ela", "nós", "vocês", "eles", "elas", "meu", "minha", "seu", "sua",
})
# What comes right after a teaching cue, up to the end of the sentence or of the quote. The lookahead leaves the
# next cue readable ("correction: say 'x'").
_LESSON = re.compile(
    r"""\b(?:say|saying|use|diga|dizemos|the correct way is|correction:|fix:|correção:|ajuste:)"""
    r"""(?=[:,]?\s*["“'‘]?((?:[^.?!"“”'‘’]|(?<=\w)['’](?=\w))+))""", re.IGNORECASE,
)
# "Nunca diga", "we don't say", "did you say", "you say", "to say".
_NOT_A_LESSON = re.compile(r"(?:\bnot|n['’]t|\bnever|\bnão|\bnunca|\byou|\bto|\binstead of)\s+$", re.IGNORECASE)


_WARNING = re.compile(r"(?:\bnot|n['’]t|\bnever|\bnão|\bnunca)\s+$", re.IGNORECASE)


def _warned_against(reply: str, natural: str) -> bool:
    """She quoted it as the wrong form ("nunca diga 'eu vai'")."""
    return any(_contains(_words(cue[1]), natural)
               for cue in _LESSON.finditer(reply) if _WARNING.search(reply[:cue.start()]))


def _lessons(reply: str) -> list[str]:
    return [_words(cue[1]) for cue in _LESSON.finditer(reply) if not _NOT_A_LESSON.search(reply[:cue.start()])]


def _heard_edit(line: str, reply: str, draft: CorrectionDraft, said: str, natural: str, language: str) -> bool:
    """Flua taught the change, whole or only the part that changes ("say 'as a full stack engineer'"), and the model
    wrote the learner's sentence with it. The changed words must be in what she taught, next to a word they keep."""
    sentence, negation = (_PT_SENTENCE, _PT_NEGATION) if language == "pt" else (_SENTENCE, _NEGATION)
    if (_private(line) or not sentence.fullmatch(draft.said) or not sentence.fullmatch(draft.natural)
            or bool(negation.search(said)) != bool(negation.search(natural))):
        return False
    old, new = said.split(), natural.split()
    prefix, suffix = _span(old, new)
    end = len(new) - suffix
    before, after = old[prefix:len(old) - suffix], new[prefix:end]
    if prefix + suffix < 2 or not after or max(len(before), len(after)) > 3:
        return False
    if {w for w in before if w in _WHO or w.isdigit()} != {w for w in after if w in _WHO or w.isdigit()}:
        return False
    parts = [new[prefix - 1:end] if prefix else [], new[prefix:end + 1] if suffix else []]
    return any(_contains(lesson, " ".join(part)) for lesson in _lessons(reply) for part in parts)


def _safe_revision(line: str, draft: CorrectionDraft, said: str, natural: str, language: str) -> bool:
    too_long = max(len(said.split()), len(natural.split())) > 20
    said, natural = _full(said, language), _full(natural, language)
    starts, sentence, negation = ((_PT_STARTS, _PT_SENTENCE, _PT_NEGATION) if language == "pt"
                                  else (_STARTS, _SENTENCE, _NEGATION))
    old, new = said.split(), natural.split()
    if (not old or not new or old[0] not in starts or new[0] not in starts
            or too_long or _private(line)):
        return False
    if not sentence.fullmatch(draft.said) or not sentence.fullmatch(draft.natural):
        return False
    if bool(negation.search(said)) != bool(negation.search(natural)):
        return False
    prefix, suffix = _span(old, new)
    shared = prefix + suffix
    removed, added = len(old) - shared, len(new) - shared
    if shared == 1 and len(old) == len(new) == 2 and prefix == 1:
        # A short subject + verb is common for beginners. Only an inflection is safe with one anchor.
        if language == "pt":
            return _supported_pt_edit(old[1:], new[1:]) and new[1] not in _PT_GRAMMAR
        return (new[1].removesuffix("s") == old[1] or old[1].removesuffix("s") == new[1])
    if max(removed, added) > 2 or shared < 2:
        return False
    before, after = old[prefix:prefix + removed], new[prefix:prefix + added]
    if language == "pt":
        if not _supported_pt_edit(before, after):
            return False
    elif not _supported_edit(before, after, new[prefix + added:]):
        return False
    # A change must teach the option being tested, not add unrelated data at the end of the phrase.
    target = _full(_words(draft.exercise.options[draft.exercise.answer]), language)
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
            or _contains(said, target) or _personal(draft.tip)
            or any(_private(value) for value in exercise.options)):
        return None
    question = exercise.question
    context = _words(question).split()
    if (not _private(question) and question.count("_") == 3 and re.search(r"(?<!\w)___(?!\w)", question)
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


def _taught_word(reply: str, word: str) -> bool:
    # Exclude words that only occur in the announcement or follow-up question.
    cue = r"(?:correction|small fix|correção|pequeno ajuste|say|use|diga|dizemos|em inglês é|in english is)"
    return bool(re.search(
        rf"""\b{cue}[:.!]?\s+['"“‘]?{re.escape(word)}(?=$|['"”’.,!])""", reply, re.IGNORECASE,
    ))


def _clip(text: object) -> object:
    """The provider does not enforce the length it was asked for; a long tip must not cost the correction."""
    if not isinstance(text, str) or len(text.strip()) <= _TIP_CAP:
        return text
    return text.strip()[:_TIP_CAP - 1].rsplit(" ", 1)[0] + "…"


def _checked(
    item: object, turns: list[PlantaoTurn], words: list[str], learner: dict[int, str], seen: set[str], language: str,
) -> tuple[int, CorrectionDraft] | str:
    """The learner's line and the correction, or why it stays out. The model's `source` is only a hint: what it
    calls spoken and Flua did not say is checked as a review, and the other way round."""
    try:
        draft = CorrectionDraft.model_validate({**item, "tip": _clip(item.get("tip"))})
    except (AttributeError, TypeError, ValidationError):
        return "invalid"
    said, natural = _words(draft.said), _words(draft.natural)
    source = item.get("source", "spoken")
    if source not in ("spoken", "review"):
        return "invalid"
    if said == natural or natural in seen:
        return "repeated"
    if not _safe_quote(draft.said) or not _safe_quote(draft.natural):
        return "unsafe_quote"
    single_word = len(natural.split()) < 2
    # Only use a single word if Flua explicitly taught it, the exercise targets
    # that word, and the learner provided the surrounding context.
    word_pattern = r"[a-záàâãéêíóôõúç]{2,32}[.!]?" if language == "pt" else r"[a-z]{2,32}[.!]?"
    if single_word and (
        source != "spoken" or draft.category != "vocabulary" or len(said.split()) < 3
        or not re.fullmatch(word_pattern, draft.natural)
        or natural != _words(draft.exercise.options[draft.exercise.answer])
    ):
        return "single_word"
    lines = [i for i, line in learner.items() if _contains(line, said) and not _contains(line, natural)]
    if not lines:
        return "not_said"

    def grounded(i: int) -> bool:
        reply = turns[i + 1].text if i + 1 < len(turns) and turns[i + 1].speaker == "flua" else ""
        heard = words[i + 1] if reply else ""
        if _warned_against(reply, natural):
            return False
        if single_word:
            return bool(_NOTE.search(reply)) and _contains(heard, natural) and _taught_word(reply, natural)
        return (bool(_NOTE.search(reply)) and _contains(heard, natural)
                or _heard_edit(turns[i].text, reply, draft, said, natural, language)
                or _safe_revision(turns[i].text, draft, said, natural, language))

    match = next((i for i in lines if grounded(i)), None)
    if match is None:
        return "unsupported_edit"
    exercise = _exercise(draft, said, natural)
    if not exercise:
        return "exercise"
    return match, draft.model_copy(update={"exercise": exercise})


def assess(
    raw: dict, turns: list[PlantaoTurn], user_id: str, session_id: str, language: str = "en",
) -> PlantaoAssessment | None:
    """Check each quote or local edit against the request window. Discard bad examples individually."""
    if (not isinstance(raw, dict) or not isinstance(raw.get("corrections"), list)
            or not raw["corrections"] and not {"highlight", "nextStep"} <= raw.keys()):
        logger.info("plantao assessment: session=%s shown=False refused=malformed", session_id)
        return None
    proposed = raw["corrections"][:3]
    next_step = _clip(raw.get("nextStep"))
    if not isinstance(next_step, str) or not next_step.strip() or _personal(next_step):
        next_step = None
    words = [_words(turn.text) for turn in turns]
    learner = {i: words[i] for i, turn in enumerate(turns) if turn.speaker == "learner"}
    announced = {i for i in learner
                 if i + 1 < len(turns) and turns[i + 1].speaker == "flua" and _NOTE.search(turns[i + 1].text)}
    corrections = []
    refused: Counter[str] = Counter()
    seen: set[str] = set()
    for item in proposed:
        result = _checked(item, turns, words, learner, seen, language)
        if isinstance(result, str):
            refused[result] += 1
            continue
        match, draft = result
        token = plantao_audio.issue_audio_token(user_id, session_id, draft.natural)
        corrections.append(PlantaoCorrection(**draft.model_dump(), audioToken=token))
        seen.add(_words(draft.natural))
        announced.discard(match)
        del learner[match]
    # Never report a clean session after discarding all its corrections, or one Flua made and the model left out.
    shown = bool(corrections) or not (announced or proposed)
    # Why a learner sees "Avaliação indisponível": counts and reasons only, never the phrases.
    logger.info(
        "plantao assessment: session=%s shown=%s proposed=%s kept=%s announced_left=%s refused=%s",
        session_id, shown, len(proposed), len(corrections), len(announced),
        ",".join(f"{reason}:{n}" for reason, n in sorted(refused.items())) or "-",
    )
    if not shown:
        return None

    highlight = None
    if raw.get("highlight") is not None:
        try:
            candidate = PlantaoHighlight.model_validate(
                {**raw["highlight"], "tip": _clip(raw["highlight"].get("tip"))})
            phrase = _words(candidate.phrase)
            if (_safe_quote(candidate.phrase) and not _personal(candidate.tip)
                    and any(turn.speaker == "learner" and _contains(words[i], phrase) for i, turn in enumerate(turns))
                    and not any(_contains(phrase, _words(item.said)) or _contains(_words(item.said), phrase)
                                for item in corrections)):
                highlight = candidate
        except (AttributeError, TypeError, ValidationError):
            pass
    if corrections:
        fallback = ("Practice the correction in a sentence about your day." if language == "pt"
                    else "Pratique a correção em uma frase sobre o seu dia.")
    else:
        fallback = ("Tell Flua more about this topic in your next session." if language == "pt"
                    else "No próximo Plantão, conte mais detalhes sobre este assunto.")
    return PlantaoAssessment(
        highlight=highlight, nextStep=next_step or fallback,
        corrections=corrections,
    )
