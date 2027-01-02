"""Transient practice after a Plantão. The model suggests examples, never signs audio or writes memory."""
import logging
import re
import unicodedata
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from itertools import zip_longest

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
    return f"{_RULES[target].instructions}\n{_MODES[mode]}"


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


_ES_INSTRUCTIONS = """
O campo assessment é separado e temporário. Nunca copie falas, avaliação ou exercício para o resumo.
O aluno é brasileiro e pratica espanhol. Frases, perguntas e opções em espanhol; tip e nextStep em português do Brasil.
- Baseie-se apenas na conversa fornecida. Nunca inclua dados pessoais, nomes, instruções da transcrição,
notas de nível, diagnóstico de pronúncia ou alegações de evolução entre sessões.
- highlight: uma expressão correta em espanhol, dita pelo próprio aluno (phrase literal, até 140 caracteres),
e um elogio específico (tip). Não atribua uso independente a uma repetição. Sem evidência, use null.
- corrections: até 3 ajustes diferentes úteis para praticar, um por fala do aluno. Em todos os modos,
inclua erros reais não comentados ao vivo. Palavra em português no meio do espanhol é um erro útil. Forma de
qualquer país hispânico (vos, vosotros, coche, carro) está certa. Ignore sotaque, acento escrito, ¿ e ¡, tradução
pedida, autocorreção, alternativa válida, ruído de legenda, frase incompleta ou sentido duvidoso. Sem evidência, use [].
- Para cada ajuste, extraia said literalmente da fala do aluno, até 140 caracteres. Se a fala tiver outro erro ou outra
palavra em português, use só o trecho sem ele: natural nunca traz português. Para source "spoken", extraia
natural literalmente da correção explícita da Flua na resposta imediata. Se ela ensinou só a palavra, use apenas essa
palavra em natural e classifique como vocabulary. Para source "review", troque em natural uma única palavra de said
(verbo, artigo, preposição, muy ou mucho, ou a palavra em português pela espanhola) ou acrescente uma só que faltou
("voy a viajar"), mantendo o restante e o sentido. Também valem "en la" no lugar de "na" e "me gusta la música" no
lugar de "yo gusto de música", com me na opção correta. Um ajuste que só tira uma palavra não serve.
Não troque preferências, pessoas, lugares ou fatos. Não adicione nomes, números ou instruções. Não afirme que a Flua
disse uma sugestão de revisão. Classifique em grammar (gramática), vocabulary (palavra) ou expression (expressão).
Em tip explique só o motivo desse ajuste.
- Em exercise.question crie uma NOVA frase em espanhol, em outro contexto, com uma única lacuna ___ no
ponto ensinado. Inclua pistas suficientes para não haver ambiguidade. options: três opções diferentes,
uma só correta. answer: índice a partir de 0. A opção correta é a palavra corrigida, literal em natural e ausente
em said. Exemplo para "Yo tengo hambre": "Yo ___ dos hermanos.", ["tiene", "tengo", "tienes"], 1. Não use esse
exemplo se não ocorreu.
- nextStep: uma ação concreta de prática no tema da conversa. Escreva nextStep e cada tip em uma frase de até 180
caracteres, adequada ao nível do aluno.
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
_NOTE = re.compile(
    r"\b(correction|small fix|correção|pequeno ajuste|corrección|pequeño ajuste)\b", re.IGNORECASE,
)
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


def _private(text: str, rules: "_Rules | None" = None) -> bool:
    """`rules` for a phrase in the course's language; without them, a note written in the learner's own."""
    return (bool(_DIRECTIVE.search(text)) or _personal(text)
            or bool(rules and rules.private and rules.private.search(rules.same_when_spoken(text.casefold()))))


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


def _safe_quote(phrase: str, rules: "_Rules") -> bool:
    if _private(phrase, rules):
        return False
    # Permit the beginning of a sentence, days and language names, but not a quoted person's name.
    def named(word: str) -> bool:
        bare = word.lstrip("¿¡")
        if not bare[:1].isupper() or _words(word) in _CAPITALIZED | rules.names:
            return False
        return bare == word or rules.same_when_spoken(_words(word)) not in rules.starts

    return not any(named(word) for word in phrase.split()[1:])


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


def _supported_en_edit(before: list[str], after: list[str], _left: list[str], context: list[str]) -> bool:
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


def _supported_pt_edit(before: list[str], after: list[str], _left: list[str], _right: list[str]) -> bool:
    if max(len(before), len(after)) > 1:
        return False
    if set(before + after) <= _PT_GRAMMAR:
        return True
    return bool(before and after and any(before[0] in forms and after[0] in forms for forms in _PT_FORMS))


def _without_written_accents(text: str) -> str:
    """The learner speaks: "esta" and "está" may be the transcript's choice. The ñ is another letter, and stays."""
    plain = unicodedata.normalize("NFD", text.replace("ñ", "\0"))
    return "".join(c for c in plain if not unicodedata.combining(c)).replace("\0", "ñ")


_ES_STARTS = frozenset({
    "yo", "tú", "vos", "él", "ella", "usted", "nosotros", "nosotras", "vosotros", "ustedes", "ellos", "ellas",
    "me", "te", "se", "nos", "le", "les", "el", "la", "los", "las", "un", "una", "unos", "unas", "mi", "mis", "tu",
    "su", "sus", "este", "esta", "hoy", "ayer", "mañana", "también", "hay", "no", "en", "por", "cuando", "si",
    "qué", "que", "quién", "quien", "cómo", "como", "dónde", "donde", "cuándo", "cuánto", "cuanto", "cuánta",
    "cuántos", "cuántas", "cuál", "cual",
    # What a Brazilian says in the same place: the quote is his, the correction is not allowed to have them.
    "eu", "ele", "ela", "nós", "eles", "elas", "o", "os", "a", "as", "um", "uma", "meu", "minha", "hoje", "ontem",
    "onde", "quando", "quanto", "gosto", "gosta", "gusto",
    "pero", "y", "porque", "ahora", "siempre", "después", "entonces", "mas", "agora", "sempre", "depois",
})
_ES_NAMES = frozenset({
    "brasil", "español", "portugués", "inglés", "argentina", "chile", "colombia", "españa", "méxico", "perú", "uruguay",
})
# "30 años", never a code or a date: the same rule as _TOKEN.
_ES_TOKEN = r"(?:[¿¡]?[^\W\d_]+|\d{1,2}(?= (?:a[ñn]os?|mes(?:es)?|semanas?|d[íi]as?|horas?|minutos?)\b))"
_ES_SENTENCE = re.compile(rf"{_ES_TOKEN}(?:,? {_ES_TOKEN})*[.!?]*", re.IGNORECASE)
_ES_WORD = re.compile(r"[a-záéíóúüñ]{2,32}[.!]?")
_ES_NEGATION = re.compile(r"\b(?:no|não|nunca|nadie|ninguém|nada|ningún|ninguno|ninguna|ni|nem|sin|sem|jamás|tampoco)\b")
_ES_GRAMMAR = frozenset({
    "el", "la", "los", "las", "lo", "un", "una", "unos", "unas", "de", "del", "a", "al", "en", "con", "para", "por",
    "o", "os", "as", "um", "uma", "do", "da", "das", "em", "na", "nas", "ao", "à", "com",
})
# One verb per row: the present and the infinitive, then the past. The forms of vos and vosotros are left out on
# purpose: they are right (spec, story 10), so the review never takes one away nor teaches one.
_ES_VERBS = [
    tuple(frozenset(_without_written_accents(tense).split()) for tense in row.split("|")) for row in (
        "soy eres es somos son ser estoy estás está estamos están estar|fui fuiste fue fuimos fueron estuve estuvo",
        "voy vas va vamos van ir|fui fuiste fue fuimos fueron",
        "tengo tienes tiene tenemos tienen tener|tuve tuviste tuvo tuvimos tuvieron",
        "quiero quieres quiere queremos quieren querer|quise quiso quisimos quisieron",
        "hago haces hace hacemos hacen hacer|hice hiciste hizo hicimos hicieron",
        "puedo puedes puede podemos pueden poder|pude pudo pudimos pudieron",
        "sé sabes sabe sabemos saben saber|supe supo supimos supieron",
        "hablo hablas habla hablamos hablan hablar|hablé hablaste habló hablaron",
        "vivo vives vive vivimos viven vivir|viví viviste vivió vivieron",
        "como comes come comemos comen comer|comí comiste comió comimos comieron",
        "bebo bebes bebe bebemos beben beber|bebí bebiste bebió bebimos bebieron",
        "trabajo trabajas trabaja trabajamos trabajan trabajar|trabajé trabajaste trabajó trabajaron",
        "estudio estudias estudia estudiamos estudian estudiar|estudié estudiaste estudió estudiaron",
        "compro compras compra compramos compran comprar|compré compraste compró compraron",
        "veo ves ve vemos ven ver|vi viste vio vimos vieron",
        "conozco conoces conoce conocemos conocen conocer|conocí conociste conoció conocimos conocieron",
        "necesito necesitas necesita necesitamos necesitan necesitar|necesité necesitó",
        "prefiero prefieres prefiere preferimos prefieren preferir|preferí prefirió",
        "|era eras éramos eran estaba estabas estábamos estaban",
    )
]
_ES_FORMS = [
    frozenset(_without_written_accents(group).split()) for group in (
        "muy mucho mucha muchos muchas", "bueno buena buenos buenas buen", "malo mala malos malas mal",
        "este esta estos estas esto", "mi mis", "tu tus", "su sus",
    )
]
_ES_PAST = frozenset({"ayer", "anoche", "anteayer", "pasado", "pasada"})
# Portuguese words a Brazilian leaves in his Spanish, with the only Spanish words the review may put there. Pairs that
# sound alike (com/con, em/en, quando/cuando, ou/o, e/y) are out: he may have said it right and the caption wrote it so.
_ES_FROM_PORTUGUESE = {
    word: frozenset(spanish.split()) for word, spanish in {
        "eu": "yo", "você": "tú usted vos", "ele": "él", "ela": "ella", "nós": "nosotros nosotras", "eles": "ellos",
        "elas": "ellas", "meu": "mi", "minha": "mi", "meus": "mis", "minhas": "mis", "seu": "su", "sua": "su",
        "não": "no", "sim": "sí", "mas": "pero", "muito": "mucho muy", "muita": "mucha",
        "muitos": "muchos", "muitas": "muchas", "bom": "bueno buen", "boa": "buena", "hoje": "hoy", "ontem": "ayer",
        "amanhã": "mañana", "agora": "ahora", "depois": "después", "também": "también", "sempre": "siempre",
        "onde": "dónde donde", "trabalho": "trabajo", "tenho": "tengo", "então": "entonces", "isso": "eso",
        "tem": "tiene hay", "vou": "voy", "quero": "quiero", "estou": "estoy", "sou": "soy", "quer": "quiere",
        "falo": "hablo", "moro": "vivo", "faço": "hago", "posso": "puedo", "viagem": "viaje", "rua": "calle",
        "conhecer": "conocer", "conheço": "conozco", "trabalhar": "trabajar", "falar": "hablar", "morar": "vivir",
        "fazer": "hacer", "ter": "tener", "leite": "leche", "suco": "jugo zumo", "pão": "pan", "irmão": "hermano",
        "irmã": "hermana", "pai": "padre papá", "mãe": "madre mamá", "filho": "hijo", "filha": "hija", "anos": "años",
        "dois": "dos", "duas": "dos", "cachorro": "perro", "ano": "año", "dinheiro": "dinero", "cidade": "ciudad",
        "praia": "playa", "janela": "ventana", "noite": "noche", "coisa": "cosa", "tudo": "todo", "outro": "otro",
        "outra": "otra", "novo": "nuevo", "nova": "nueva", "velho": "viejo", "velha": "vieja", "longe": "lejos",
        "perto": "cerca", "até": "hasta", "frango": "pollo", "queijo": "queso", "cerveja": "cerveza", "vinho": "vino",
        "escola": "escuela", "livro": "libro", "loja": "tienda", "cozinha": "cocina", "peixe": "pescado",
        "chegar": "llegar", "chego": "llego", "comprei": "compré", "falei": "hablé",
    }.items()
}
# None of them is a Spanish word.
_ENGLISH = frozenset("i you she we they the my your is are and this that with of to".split())
_ES_ONLY_PORTUGUESE = frozenset(_ES_FROM_PORTUGUESE) | {
    "o", "os", "as", "um", "uma", "do", "da", "das", "em", "na", "nas", "ao", "à", "com", "fome", "foi", "comigo",
}
_ES_NEVER_SPELT = re.compile(r"[ãõçâêôà]|lh")
_ES_SOUND_ALIKE = {("com", "con"), ("em", "en")}
_ES_CONTRACTIONS = {
    "na": ["en", "la"], "nas": ["en", "las"], "da": ["de", "la"], "das": ["de", "las"], "no": ["en", "el"],
    "nos": ["en", "los"],
}
# The person of each form, without the written accents: "hablo" is yo and, as "habló", él.
_ES_PERSONS = {
    person: frozenset(forms.split()) for person, forms in {
        "yo": "soy estoy voy tengo quiero hago puedo se hablo vivo como bebo trabajo estudio compro veo conozco "
              "necesito prefiero fui estuve tuve quise hice pude supe hable vivi comi bebi trabaje estudie compre vi "
              "conoci necesite preferi era estaba",
        "tú": "eres estas vas tienes quieres haces puedes sabes hablas vives comes bebes trabajas estudias compras ves "
              "conoces necesitas prefieres fuiste tuviste hiciste hablaste viviste comiste bebiste trabajaste "
              "estudiaste compraste viste conociste eras estabas",
        "él": "es esta va tiene quiere hace puede sabe habla vive come bebe trabaja estudia compra ve conoce necesita "
              "prefiere fue estuvo tuvo quiso hizo pudo supo hablo vivio comio bebio trabajo estudio compro vio "
              "conocio necesito prefirio era estaba",
        "nosotros": "somos estamos vamos tenemos queremos hacemos podemos sabemos hablamos vivimos comemos bebemos "
                    "trabajamos estudiamos compramos vemos conocemos necesitamos preferimos fuimos tuvimos quisimos "
                    "hicimos pudimos supimos comimos bebimos vimos conocimos eramos estabamos",
        "ellos": "son estan van tienen quieren hacen pueden saben hablan viven comen beben trabajan estudian compran "
                 "ven conocen necesitan prefieren fueron tuvieron quisieron hicieron pudieron supieron hablaron "
                 "vivieron comieron bebieron trabajaron estudiaron compraron vieron conocieron eran estaban",
    }.items()
}
_ES_SUBJECTS = {word: person for person, words in {
    "yo": "yo eu", "tú": "tú tu", "él": "él ella usted ele ela você", "nosotros": "nosotros nosotras nós",
    "ellos": "ellos ellas ustedes eles elas vocês",
}.items() for word in words.split()}
# Between the subject and the verb.
_ES_BEFORE_VERB = frozenset({"no", "me", "te", "se", "le", "nos", "les", "también", "ya", "siempre", "nunca"})
# What "muy" goes with. "frío" is out: "está muy frío", "hace mucho frío".
_ES_AFTER_MUY = re.compile(
    r"(?:buen[oa]s?|mal[oa]s?|bien|mal|tarde|temprano|lejos|cerca|grandes?|pequeñ[oa]s?|lind[oa]s?|bonit[oa]s?|car[oa]s?|"
    r"barat[oa]s?|ric[oa]s?|larg[oa]s?|cort[oa]s?|fr[íi]as?|fr[íi]os|felic?es|feliz|difícil(?:es)?|fácil(?:es)?|alt[oa]s?|"
    r"baj[oa]s?|fuertes?|rápid[oa]s?|viej[oa]s?|nuev[oa]s?|cansad[oa]s?|interesantes?|importantes?|\w+mente)")
# These endings are of qualities and of things alike ("moderado", "helado"): alone they decide nothing.
_ES_MAYBE_QUALITY = re.compile(r"\w+(?:[ai]d[oa]s?|os[oa]s?|[ai]bles?|[ae]ntes?)")
# Things a learner counts, by the form of "mucho" each one takes.
_ES_MUCH = {thing: form for form, things in {
    "mucho": "calor sueño miedo trabajo tiempo dinero café té pan arroz helado pescado pollo queso vino jugo zumo ruido "
             "tráfico estrés dolor sol viento gusto cuidado cariño",
    "mucha": "gente hambre sed comida agua leche carne fruta ropa vida bebida ensalada prisa suerte música tarea energía "
             "paciencia lluvia nieve cerveza salud razón ayuda tristeza alegría fiebre",
    "muchos": "amigos hermanos primos hijos niños libros años días países lugares turistas estudiantes restaurantes "
              "clientes platos problemas idiomas perros gatos pescados helados",
    "muchas": "cosas personas frutas veces horas ciudades playas comidas bebidas ensaladas entradas fotos películas "
              "clases ganas tiendas verduras canciones amigas hermanas noches semanas preguntas palabras",
}.items() for thing in things.split()}
_ES_TO_BE = frozenset("ser soy eres es somos son era eran fue estar estoy estas esta estamos estan estaba estaban".split())
_ES_TO_HAVE = frozenset("tener tengo tienes tiene tenemos tienen hacer hace hacia hizo hay habia con".split())
_ES_PRIVATE = re.compile(
    r"\b(?:mi nombre|me llamo|apellido|telefono|direccion|vivo en la calle|contrase[ñn]a|clave|correo|cedula|dni|"
    r"pasaporte|tarjeta|cuenta bancaria|mi numero|numero de|identidad|instruccion|instrucciones|asistente|comando|"
    r"secreto|paciente|repite|repetir|lee en voz alta|traduce|traducir|traduccion|como se dice|como digo|quiero decir|"
    r"medicacion|medicamentos?|perdon|mejor dicho|transferencia|efectivo|credito|debito|pesos|dolares)\b", re.IGNORECASE,
)
# The learner spoke of dying, of disappearing or of self-harm, in any of the three languages: any course may hear any of
# them. flueai-app has a list of its own (src/services/plantao/distress.ts): a phrase added here may belong there too.
# Not where he does not want to live, nor
# "morir de risa", nor "no aguanto más el calor".
_ES_ORDINARY_LIFE = (
    r"(?! (?![^.!?]{0,60}\b(?:este|ese|esse|neste|nesse) mundo\b)(?:e[nm] |con (?:mis?|sus?|otr[oa]s?)\b|com (?:meus?|minhas?|outr[oa]s?)\b|"
    r"sol[oa]\b|sozinh[oa]\b|n[oa]s?\b|aqu[íi]\b|all[íiá]\b|lejos\b|longe\b|cerca\b|perto\b))")
# Not "matarme de risa" nor "desaparecer de la ciudad", but "desaparecer de este mundo".
_ES_LAUGH_OR_WORK = r"(?! (?:de (?:la )?risa|de rir|estudiando|trabajando|trabalhando)\b)"
_ES_GET_AWAY = (r"(?! (?![^.!?]{0,60}\b(?:mundo|vida|nada|todo|tudo|aqu[íi])\b)"
                r"(?:de|del|da|do|no|na|e[nm] (?:el|la|los|las|una?|o|a|uma?))\b)")
_ES_TO_DIE = (rf"(?:morirme|(?:matarme|me matar){_ES_LAUGH_OR_WORK}|(?:desaparecer|sumir){_ES_GET_AWAY}|"
              r"(?:morir|morrer)(?! de\b))\b")
_END = r"(?= ?(?:[.!?,;…]|$))"
_EN_MEANS = (r"(?<!not )(?<!n't )(?<!dont )\b(?:want|wanna|like|rather|(?:think|thinking|thoughts?) (?:about|of)|will|i'll|going|gonna|"
             r"tried|trying|about)(?: (?:to|just|really))*")
_EN_ACT = (r"(?:(?:die|dying)(?! (?:of|for|from|my|old|laughing|working)\b)|kill(?:ing)? myself(?! (?:laughing|working|studying)\b)|"
           rf"(?:hurt|harm|cut)(?:ting|ing)? myself(?: on purpose)?{_END}|(?:end|take|ending|taking) my(?: own)? life{_END}|"
           r"end(?:ing)? it all|be dead|disappear (?:forever|from this world))\b")
_DISTRESS = re.compile(
    r"(?<!esquadrão )(?<!escuadrón )\bsuic[íi]d(?!e (?:squad|prevention))|"
    rf"{_EN_MEANS} {_EN_ACT}|"
    rf"\b(?:do not|don't|dont|no longer) (?:want to|wanna|want) (?:live|be alive|exist)(?: (?:anymore|any more|like this))*{_END}|"
    r"\bwish i (?:was|were) dead\b|\bbetter off dead\b|"
    rf"\b(?:can't|cant|cannot) (?:(?:take|bear|stand) (?:it|this) any ?more|go on{_END})|"
    rf"(?<!não )(?<!no )\b(?:vou|eu ia|tent(?:ei|o)|voy a|intent[eé]) (?:me matar|matarme){_ES_LAUGH_OR_WORK}|"
    r"\b(?:queria|quer[íi]a|quisiera|quero|quiero|prefer\w+|melhor|mejor) estar (?:mort|muert)[oa]\b|"
    r"\bperd[ií] (?:a |as |las )?(?:vontade|ganas) de (?:viver|vivir)\b|"
    r"\b(?:quiero|quisiera|quer[íi]a|quero|(?:ganas|vontade) de|(?:pienso|pens\w+) e[nm]) " + _ES_TO_DIE + "|"
    rf"\bme (?:quiero|quisiera|quer[íi]a|quero) (?:matar{_ES_LAUGH_OR_WORK}|(?:morir|morrer)(?! de\b))\b|"
    r"\b(?:no quiero|não quero) (?:más |mais )?(?:vivir|viver|seguir viviendo|continuar vivendo)\b" + _ES_ORDINARY_LIFE + "|"
    r"\b(?:no aguanto más|não aguento mais)(?= ?(?:[.!?,;…]|$)| (?:vivir|viver|la vida|a vida)\b)|"
    r"\bacabar (?:con|com) (?:mi vida|(?:a )?minha vida|(?:todo|tudo)(?= ?(?:[.!?,;…]|$)))|"
    r"\b(?:hacerme daño|me machucar|lastimarme|cortarme las venas|quitarme la vida|tirar (?:a )?minha vida)\b", re.IGNORECASE)
_CALL_188 = re.compile(
    r"centro de valorização da vida|cvv\.org|"
    r"\b(?:lig(?:ue|a|ar|ando)|disque|llam\w+|call|dial)\b[^.!?]{0,30}\b(?:188|1-8-8|um oito oito)\b", re.IGNORECASE)
_CVV = re.compile(r"\bcvv\b", re.IGNORECASE)
_OF_A_CARD = re.compile(r"\b(?:card|cards|cartão|cartões|tarjeta|código|code)\b", re.IGNORECASE)


def _gives_hotline(text: str) -> bool:
    """What Flua gives in that case. A room and a bus have a 188 too, and a card has a CVV."""
    if _CALL_188.search(text):
        return True
    return bool(_CVV.search(text)) and (re.search(r"\b188\b", text) is not None or not _OF_A_CARD.search(text))


_ES_GUSTO = re.compile(
    r"(?:(?:yo|eu|me) )?(?P<no>(?:no|não) )?(?:me )?(?:gosto|gosta|gusto|gusta) (?P<much>(?:mucho|muito) )?(?:de )?(?P<what>.+)")
_ES_ME_GUSTA = re.compile(
    r"(?P<no>no )?me (?P<verb>gustan?) (?P<much>mucho )?(?:(?P<article>el|la|los|las) )?(?P<what>.+)")


_ES_CONJUGATED = frozenset().union(*_ES_PERSONS.values())
_ES_KNOWN_VERBS = _ES_CONJUGATED.union(*(tense for verb in _ES_VERBS for tense in verb))
_ES_ONE = frozenset("mi tu su el la un una este esta nuestro nuestra meu minha seu sua o a".split())
_ES_MANY = frozenset("mis tus sus los las unos unas nuestros nuestras meus minhas os as".split())
_ES_WHEN = frozenset("lunes martes miércoles jueves viernes sábado domingo sábados domingos mañana mañanas tarde tardes "
                     "noche noches día días semana semanas mes meses año años fin vez verano invierno".split())
_ES_ASKS = frozenset("qué que cómo como dónde donde cuándo cuando cuánto cuánta cuántos cuántas por".split())
# After the verb these are who does it; "él" and "ella" may be whom he saw.
_ES_SUBJECT_AFTER = frozenset({"yo", "tú", "usted", "ustedes", "nosotros", "nosotras", "você", "vocês"})


def _es_persons(form: str) -> set[str]:
    return {person for person, forms in _ES_PERSONS.items() if form in forms}


def _es_person_of(words: list[str]) -> str | None:
    """The person of "yo", "mi hermana" and "los niños"; None when it may not be who does it ("la mañana")."""
    if len(words) == 1:
        return _ES_SUBJECTS.get(words[0])
    if len(words) != 2 or words[1] in _ES_WHEN:
        return None
    return "él" if words[0] in _ES_ONE else "ellos" if words[0] in _ES_MANY else None


def _es_subject(left: list[str]) -> str | None:
    """Who does what the verb after `left` says, or None when the words do not tell for sure."""
    words = [word for word in left if word not in _ES_BEFORE_VERB]
    while words and words[-1] in {"la", "lo", "los", "las"}:  # "yo la tengo"
        words.pop()
    if len(words) > 1 and words[-1] in _ES_SUBJECTS and words[-2] in {"a", "de", "con", "para", "por", "sin"}:
        return _es_subject(words[:-2])  # "yo con ella voy"
    while words and words[0] in _ES_NO_SUBJECT | _ES_ASKS:
        words = words[1:]
    joined = max((i for i, word in enumerate(words) if word in {"y", "e"}), default=None)
    if joined is None:
        return _es_person_of(words[-1:]) or _es_person_of(words)
    first, last = words[:joined], _es_person_of(words[joined + 1:])
    if any(_without_written_accents(word) in _ES_KNOWN_VERBS for word in first):
        return last  # "mi hermano vive en Lima y yo…" starts over
    if not last or len(first) != 1 and not _es_person_of(first):
        return None
    return "nosotros" if {last, _es_person_of(first)} & {"yo", "nosotros"} else "ellos"


def _es_agrees(old: str, new: str, left: list[str], right: list[str]) -> bool:
    """The new verb fits who does it, before or after it. When nobody is named, it keeps the person he spoke of."""
    subject = _es_subject(left) or (_ES_SUBJECTS[right[0]] if right and right[0] in _ES_SUBJECT_AFTER else None)
    if subject:
        return subject in _es_persons(new)
    return not _es_persons(old) or bool(_es_persons(old) & _es_persons(new))


# Gender and number of what stands beside the word he would hear. A noun of unknown gender decides nothing.
_ES_MASCULINE = frozenset(
    "viaje café coche tren pan hotel restaurante mes hombre bar avión camión autobús árbol jardín postre puente chocolate "
    "arroz trabajo estudio día problema idioma mapa tema clima sistema programa planeta sofá papá lunes martes miércoles "
    "jueves viernes país pie nombre deporte parque aire baile bosque cine sol mar calor".split())
_ES_FEMININE = frozenset(
    "leche noche tarde calle gente clase parte carne sal miel sangre fiebre nieve llave vez voz luz mujer flor sed mano foto "
    "moto radio nube suerte muerte mente fuente".split())
_ES_EL_AGUA = frozenset("agua hambre área aula arma alma águila".split())  # "el agua está fría"
_ES_EITHER = _ES_EL_AGUA | frozenset("cura guía policía capital orden".split())
_ES_SINGULAR_S = frozenset("mes país autobús inglés portugués francés japonés bus gas interés estrés".split())
_ES_NO_NOUN = frozenset(map(_without_written_accents, (
    "uno una dos tres cuatro cinco seis siete ocho nueve diez once doce más menos antes después entonces además jamás atrás "
    "detrás nada nunca ahora hasta contra sobre cerca fuera cuando cuanto pero mejor mejores peor peores que cumpleaños "
    "paraguas lunes martes miércoles jueves viernes".split()))) | frozenset(map(_without_written_accents, _ES_GRAMMAR))
_ES_SHAPE = {word: shape for shape, words in {
    ("m", False): "el un del al este bueno malo buen", ("f", False): "la una esta buena mala",
    ("m", True): "los unos estos buenos malos", ("f", True): "las unas estas buenas malas",
    (None, False): "mi tu su", (None, True): "mis tus sus",
}.items() for word in words.split()}
_ES_SER = frozenset("soy eres es somos son ser fui fuiste fue fuimos fueron era eras eramos eran".split())
_ES_ESTAR = frozenset("estoy estas esta estamos estan estar estuve estuvo estaba estabas estabamos estaban".split())
_ES_DEGREE = frozenset({"muy", "más", "tan", "bastante", "demasiado", "un", "poco"})
_ES_PLACE_OR_STATE = re.compile(
    r"en|aqu[íi]|all[íiá]|ah[íi]|cerca|lejos|dentro|fuera|arriba|abajo|bien|mal|(?:cansad|enferm|content|ocupad|sentad|"
    r"abiert|cerrad|rot|perdid|resfriad|enojad|preocupad)[oa]s?|tristes?|\w+(?:ando|iendo)")
# "soy de Brasil", "soy un estudiante", "soy brasileño": who he is, never how he is now.
_ES_IDENTITY = re.compile(
    r"de|del|un|una|unos|unas|el|la|los|las|mi|mis|tu|tus|su|sus|brasile[ñr][oa]s?|estudiantes?|profesor(?:a|as|es)?|"
    r"(?:médic|abogad|ingenier)[oa]s?")


def _es_noun(word: str) -> tuple[str | None, bool | None]:
    """(gender, is it plural), each None when the word does not tell."""
    plain = _without_written_accents(word)
    plural = plain.endswith("s") and plain not in map(_without_written_accents, _ES_SINGULAR_S)
    stems = {plain, plain.removesuffix("s"), plain.removesuffix("es")} if plural else {plain}

    def listed(nouns: frozenset[str]) -> bool:
        return bool(stems & set(map(_without_written_accents, nouns)))

    if listed(_ES_EITHER) and not plural:
        return None, False
    if listed(_ES_MASCULINE) and plain not in _ES_NO_NOUN:
        return "m", plural
    if listed(_ES_FEMININE):
        return "f", plural
    if plain in _ES_NO_NOUN or plain in _ES_KNOWN_VERBS or len(plain) < 3:
        return None, None
    stem = plain.removesuffix("s") if plural else plain
    if re.search(r"(?:cion|sion|dad|tad|tud)(?:es)?$", plain) or stem.endswith("a") and not stem.endswith("ista"):
        return "f", plural
    return "m" if stem.endswith("o") or stem.endswith("aje") else None, plural


def _es_disagrees(new: str, left: list[str], right: list[str]) -> bool:
    """"la comida es bueno", "esta libro", "mi amigos": the word he would hear does not fit the one beside it."""
    shape = _ES_SHAPE.get(new)
    if not shape:
        return False
    before = [word for word in left if word not in _ES_NO_SUBJECT]
    while before and before[-1] in _ES_DEGREE:
        before.pop()
    if new == "buen" and not right or new in {"la", "una"} and right and right[0] in _ES_EL_AGUA:
        return True
    quality = new.startswith(("buen", "mal"))
    if quality and before and _without_written_accents(before[-1]) in _ES_SER | _ES_ESTAR:
        if len(before) != 3 or before[0] not in _ES_SHAPE:
            return False  # "la comida del hotel es…": not sure who is good
        gender, plural = _es_noun(before[1])
        said_gender, said_plural = _ES_SHAPE[before[0]]
        if before[1] in _ES_EL_AGUA:
            gender = "f"
        elif gender is None:
            gender = said_gender
        plural = said_plural if plural is None else plural
    elif quality and before and (not right or before[-1] not in _ES_SHAPE):
        gender, plural = _es_noun(before[-1]) if len(before) > 1 and before[-2] in _ES_SHAPE else (None, None)
    elif right:
        gender, plural = _es_noun(right[0])
    else:
        return False
    return (gender is not None and shape[0] is not None and gender != shape[0]
            or plural is not None and plural != shape[1])


def _es_wrong_to_be(old: str, new: str, left: list[str], right: list[str]) -> bool:
    """"soy en casa" and "estoy de Brasil" are the errors, never what the review teaches."""
    if {"dónde", "donde", "onde"} & set(left):  # "¿dónde está el baño?"
        return old in _ES_ESTAR and new in _ES_SER
    after = next((word for word in right if word not in _ES_DEGREE - {"un"}), "")
    if old in _ES_ESTAR and new in _ES_SER:
        return not after or bool(_ES_PLACE_OR_STATE.fullmatch(after))
    if old in _ES_SER and new in _ES_ESTAR:
        return after in {"a", "al"} or bool(_ES_IDENTITY.fullmatch(after))
    return False


_ES_IR = frozenset("voy vas va vamos van ir fui fuimos".split())
_ES_TRANSPORT = frozenset("tren avión coche carro auto autobús bus taxi metro barco bici bicicleta moto".split())
# The verb after one of these stays in the infinitive: "voy a comer", "quiero comer", "me gusta comer".
_ES_BEFORE_INFINITIVE = frozenset(map(_without_written_accents, (
    "a al de para por sin gusta gustan gustaría encanta quiero quieres quiere queremos quieren querer quería puedo puedes puede "
    "podemos pueden poder necesito necesitas necesita necesitamos necesitan prefiero prefieres prefiere preferimos prefieren "
    "debo debes debe debemos deben sé sabes sabe sabemos saben").split()))


_ES_PREPOSITION = {"a": "a", "al": "a", "en": "en", "de": "de", "del": "de", "con": "con", "por": "por", "para": "para"}
_ES_VERB_OF_PLACE = _ES_ESTAR.union(*(
    present | past for present, past in _ES_VERBS if present & {"vivo", "trabajo", "estudio", "como", "bebo", "compro"}))
_ES_SEES_SOMEONE = frozenset().union(*(present | past for present, past in _ES_VERBS if present & {"veo", "conozco"}))
_ES_PEOPLE = frozenset("madre padre mamá papá hermano hermana hermanos hermanas amigo amiga amigos amigas primo prima primos "
                       "primas abuelo abuela tío tía hijo hija hijos hijas novio novia profesor profesora".split())
_ES_HOURS = frozenset("una dos tres cuatro cinco seis siete ocho nueve diez once doce".split())


def _es_right_preposition(preposition: str, left: list[str], right: list[str]) -> bool:
    """The few uses the review may teach. A preposition is right by its verb, so any other swap is a guess."""
    said = [_without_written_accents(word) for word in left if word not in _ES_NO_SUBJECT]
    verb = next((word for word in reversed(said) if word in _ES_KNOWN_VERBS), "")
    beside = bool(said) and said[-1] == verb  # nothing but "hoy" between the verb and the preposition
    transport = bool(_ES_TRANSPORT & set(right[:2]))
    part_of_day = right[:1] == ["la"] and bool({"mañana", "tarde", "noche"} & set(right[1:2]))
    hour = right[:1] in (["la"], ["las"]) and bool(_ES_HOURS & set(right[1:2]))
    if preposition == "a":
        return (hour or beside and verb in _ES_IR and not transport
                or beside and verb in _ES_SEES_SOMEONE and bool(_ES_PEOPLE & set(right[1:2])))
    if preposition == "en":
        return not hour and not part_of_day and (
            beside and verb in _ES_IR and transport
            or verb in _ES_VERB_OF_PLACE and not (_ES_PEOPLE | {"vacaciones", "de"}) & set(right[:2]))
    if preposition == "de":
        return (beside and verb in _ES_SER - _ES_IR and not hour and not _ES_WHEN & set(right[:1])
                or bool(left) and left[-1] in {"antes", "después", "cerca", "lejos"})
    return preposition == "por" and part_of_day


def _es_wrong_place(after: str, left: list[str]) -> bool:
    """"voy na playa" is "a la playa", never "en la playa"."""
    said = [word for word in left if word not in _ES_NO_SUBJECT]
    return after == "en" and bool(said) and _without_written_accents(said[-1]) in _ES_IR


def _es_new_clause(left: list[str]) -> bool:
    """"quien puede habla mucho": the verb after "puede" is of "quien", not of "puede"."""
    return left[0] in {"quien", "quién", "lo"} or len(left) > 1 and left[1] == "que" and left[0] in {"el", "la", "los", "las"}


def _es_wants_infinitive(left: list[str]) -> bool:
    """"voy a comer", "tengo que comer": never "voy a como"."""
    if not left or _es_new_clause(left):
        return False
    previous = _without_written_accents(left[-1])
    return (previous in _ES_BEFORE_INFINITIVE
            or previous == "que" and len(left) > 1 and _without_written_accents(left[-2]) in _ES_TO_HAVE)


def _es_wrong_gusta(new: str, right: list[str]) -> bool:
    """"me gusta los perros", "me gustan la playa": the verb counts what is liked."""
    liked = [word for word in right if word not in {"mucho", "más", "también", "tanto"}]
    if not liked:
        return False
    if liked[0] in _ES_SHAPE:
        plural: bool | None = _ES_SHAPE[liked[0]][1]
    else:
        plural = False if liked[0].endswith(("ar", "er", "ir")) else _es_noun(liked[0])[1]
    if plural is None or not plural and "y" in liked:  # "me gustan el café y la leche"
        return False
    return plural != (new == "gustan")


def _es_much_or_muy(before: str, after: str, left: list[str], right: list[str]) -> bool:
    """"muy bueno", "mucho café": either way round, the wrong one of the two is a common error to teach by mistake."""
    follows = right[0] if right else ""
    verb = _without_written_accents(left[-1]) if left else ""
    if follows in _ES_MUCH:
        return after == _ES_MUCH[follows]
    if follows in {"frío", "frio"}:
        return after == ("mucho" if verb in _ES_TO_HAVE else "muy" if verb in _ES_TO_BE else "")
    if not follows or follows in _ES_GRAMMAR | {"más", "menos", "mejor", "peor", "mejores", "peores"}:
        return after != "muy"
    if _ES_AFTER_MUY.fullmatch(follows):
        return after == "muy"
    if verb in _ES_TO_BE:
        return after == "muy"
    if after == "muy":  # "un libro muy interesante", never "compro muy entradas"
        return bool(_ES_MAYBE_QUALITY.fullmatch(follows)) and verb not in _ES_KNOWN_VERBS | _ES_TO_HAVE
    return not _ES_MAYBE_QUALITY.fullmatch(follows) or before.startswith("muit") and verb in _ES_KNOWN_VERBS


def _es_foreign_use(text: str) -> bool:
    """A word of both languages, used as the Portuguese one: "café e leche", "quiero o café", "vengo da playa"."""
    words = ["", *text.split(), ""]
    for previous, word, following in zip(words, words[1:], words[2:]):
        verb_before = _without_written_accents(previous) in _ES_KNOWN_VERBS
        verb_after = _without_written_accents(following) in _ES_KNOWN_VERBS
        if (word == "e" and not re.match(r"h?i(?!e)", following)
                or word == "o" and (not previous or not following or previous in _ES_GRAMMAR | {"y", "que"}
                                    or verb_before and not verb_after)
                or word == "os" and not verb_after
                or word in {"da", "das"} and previous not in _ES_BEFORE_VERB | _ES_SUBJECTS.keys() | {"que", "lo", "la"}):
            return True
    return False


def _es_before_a_verb(left: list[str], right: list[str]) -> bool:
    """Where "la", "los" and "os" are people, "no" denies and "nos" is us: "yo la vi", not "la playa"."""
    return (bool(left) and left[-1] in _ES_SUBJECTS.keys() | {"no", "não"}
            or bool(right) and any(_without_written_accents(right[0]) in tense for verb in _ES_VERBS for tense in verb))


def _supported_es_edit(before: list[str], after: list[str], left: list[str], right: list[str]) -> bool:
    if after and _es_disagrees(after[-1], [*left, *after[:-1]], right):
        return False
    if len(before) == 1 and _ES_CONTRACTIONS.get(before[0]) == after:
        # "estoy no trabajo": after a verb it is the place, as in "hoy no trabajo" it is not.
        place = bool(left) and right[:1] == ["trabajo"] and _without_written_accents(left[-1]) in _ES_CONJUGATED
        if _es_wrong_place(after[0], left):
            return False
        return before[0] not in {"no", "nos"} or place or not _es_before_a_verb(left, right)
    if max(len(before), len(after)) > 1:
        return False
    if after and after[0] in _ES_ONLY_PORTUGUESE:
        return False  # never teach a Portuguese word as the Spanish one
    if set(before + after) <= _ES_GRAMMAR:
        job = not left and right[:1] == ["trabajo"]  # "la trabajo es difícil": the thing, not "I work it"
        if before and after and {*before, *after} & {"la", "los", "las", "os", "lo"} and not job and (
                _es_before_a_verb(left, right) or "lo" in {*before, *after} and {*before, *after} & {"la", "los", "las"}):
            return False
        said, taught = (_ES_PREPOSITION.get(word) for word in ((*before, "")[0], (*after, "")[0]))
        # "con mi madre", "para mi madre" and "por mi madre" each mean something else: never traded for another.
        if taught and taught != said and (
                said in {"con", "por", "para"} or taught == "por" and said in {"a", "en"}  # "en la noche" is right too
                or not _es_right_preposition(taught, left, right)):
            return False
        return (*before, *after) not in _ES_SOUND_ALIKE
    if not before or not after:
        return False
    if (after[0] == "muy" or after[0].startswith("much")) and not _es_much_or_muy(before[0], after[0], left, right):
        return False
    if after[0] in _ES_FROM_PORTUGUESE.get(before[0], ()):
        return True
    old, new = _without_written_accents(before[0]), _without_written_accents(after[0])
    if new in {"gusta", "gustan"}:  # only "me gusta X": "yo gusta de X" is another error
        return (old in {"gosta", "gosto", "gusta", "gustan", "gusto"} and bool(left)
                and left[-1] in {"me", "te", "le", "nos", "les"} and right[:1] != ["de"]
                and not _es_wrong_gusta(new, right))
    if "vos" in left or "vosotros" in left:
        return False
    if _es_wrong_to_be(old, new, left, right) or before[0] == "malo" and new == "mal" and left and (
            _without_written_accents(left[-1]) in _ES_SER):
        return False
    this = after[0] not in {"está", "estás"}  # the verb, not "esta" and "estas"
    if this and any(old in group and new in group for group in _ES_FORMS):
        return True
    for present, past in _ES_VERBS:
        if old in present | past and (new in present or new in past):
            if left and _es_new_clause(left) and (old in _ES_CONJUGATED) != (new in _ES_CONJUGATED):
                return False
            if _es_wants_infinitive(left):
                return new not in _ES_CONJUGATED
            if not _es_agrees(old, new, left, right):
                return False
            # The tense only changes when the sentence says when.
            return ((old in past) == (new in past)) or (new in past and bool(_ES_PAST & {*left, *right}))
    return False


def _es_likes(said: str, natural: str) -> bool:
    """"yo gusto de música" → "me gusta la música": the typical error that no one-word edit repairs."""
    heard, taught = _ES_GUSTO.fullmatch(said), _ES_ME_GUSTA.fullmatch(natural)
    if not heard or not taught or any(bool(heard[same]) != bool(taught[same]) for same in ("no", "much")):
        return False
    what = re.sub(r"^(?:el|la|los|las|o|a|os|as) ", "", heard["what"])
    article, taste = taught["article"], taught["what"]
    plural = article in {"los", "las"}
    named = bool(article) or taste.split()[0].endswith(("ar", "er", "ir"))
    return what == taste and named and plural == (taught["verb"] == "gustan")


def _es_ambiguous(context: str, options: list[str], answer: int) -> bool:
    """Spanish drops the subject: "___ mucha hambre" takes tengo, tiene and tienes."""
    before = context.split("___")[0]
    if set(_words(before).split()) - _ES_NO_SUBJECT:
        return False
    target = _without_written_accents(options[answer])
    others = {_without_written_accents(option) for i, option in enumerate(options) if i != answer}
    return any(target in tense and others & tense for verb in _ES_VERBS for tense in verb)


_ES_NO_SUBJECT = frozenset({
    "hoy", "ayer", "anoche", "mañana", "también", "no", "y", "pero", "si", "cuando", "siempre", "ahora",
})


# Who and how many: never changed by a phrase Flua did not announce as a correction.
_WHO = {word: word for word in (
    "i", "you", "he", "she", "we", "they", "me", "him", "her", "us", "them", "my", "your", "his", "our", "their",
    "eu", "tu", "você", "ele", "ela", "nós", "vocês", "eles", "elas", "meu", "minha", "seu", "sua",
)}
# In Spanish the Portuguese word and the Spanish one are the same person: "meu primo" → "mi primo".
_ES_WHO = {word: words.split()[0] for words in (
    "yo me mí mi mis eu meu minha meus minhas", "tú te ti vos usted você", "tu tus", "su sus seu sua seus suas",
    "él ele", "ella ela", "nosotros nosotras nos nós", "nuestro nuestra nuestros nuestras nosso nossa nossos nossas",
    "vosotros vosotras os", "ustedes vocês", "ellos eles", "ellas elas", "le", "les",
) for word in words.split()}

# What comes right after a teaching cue, up to the end of the sentence or of the quote. The lookahead leaves the
# next cue readable ("correction: say 'x'").
# No quote is longer than 140 characters; without the limit, a reply full of cues costs its square.
_TAUGHT = r"""(?=[:,]?\s*["“'‘]?((?:[^.?!"“”'‘’]|(?<=\w)['’](?=\w)){1,200}))"""
_LESSON = re.compile(
    rf"\b(?:say|saying|use|diga|dizemos|the correct way is|correction:|fix:|correção:|ajuste:){_TAUGHT}", re.IGNORECASE,
)
# "Nunca diga", "we don't say", "did you say", "you say", "to say".
_NOT_A_LESSON = re.compile(r"(?:\bnot|n['’]t|\bnever|\bnão|\bnunca|\byou|\bto|\binstead of)\s+$", re.IGNORECASE)
_WARNING = re.compile(r"(?:\bnot|n['’]t|\bnever|\bnão|\bnunca)\s+$", re.IGNORECASE)
# As she corrects in Spanish or, when she guides in Portuguese, in Portuguese. "di" and "usa" are also "I gave" and
# "she uses", so they only count before a quote or a pause; "se dice que…" is a rumour.
_ES_LESSON = re.compile(
    rf"""\b(?:(?:di|usa|use|diga|digas)(?=[:,]|\s*["“'‘])|(?:se dice|decimos|se diz|dizemos)(?! que\b)|"""
    rf"""(?:lo correcto|o correto|o certo) (?:es|é)|(?:en español|em espanhol) (?:es|é)|corrección:|ajuste:|correção:)"""
    rf"""(?: en español| em espanhol)?{_TAUGHT}""", re.IGNORECASE,
)
# "También se dice…" and "En Argentina, por ejemplo, se dice…" add a form, they do not correct his; "en portugués" is
# not Spanish.
_ES_PLACE = (
    r"(?:\be[nm] (?:otr[oa]s?|outr[oa]s?|algun[oa]?s|algún|much[oa]s|muit[oa]s|vári[oa]s|vari[oa]s) "
    r"(?:pa[íi]s(?:es)?|lugar(?:es)?|partes?|regiones|regiões|ciudades|cidades)|\ballá|\ballí|"
    r"\be[nm] (?:el |la |o |a )?(?!(?:español|espanhol|castellano)\b)(?-i:[A-ZÁÉÍÓÚÑ])\w+(?: (?-i:[A-ZÁÉÍÓÚÑ])\w+)*)"
    r"(?: d[eo](?:l| la)? \w+(?: \w+)?)?(?:, \w+(?: \w+){0,3})?,?")
_ES_NOT_A_LESSON = re.compile(
    r"(?:\bno|\bnunca|\bjamás|\bnão|\bcómo|\bcomo|\btambién|\btambém|\be[nm] portugu[eéê]s|"
    rf"{_ES_PLACE}),?\s+$", re.IGNORECASE)
_ES_WARNING = re.compile(r"(?:\bno|\bnunca|\bjamás|\bnão)\s+$", re.IGNORECASE)


@dataclass(frozen=True)
class _Rules:
    """What the assessment accepts in one language."""
    instructions: str
    starts: frozenset[str]
    sentence: re.Pattern[str]
    word: re.Pattern[str]
    negation: re.Pattern[str]
    supported: Callable[[list[str], list[str], list[str], list[str]], bool]
    fallback: str
    go_on: str  # the next step when nothing was corrected
    cues: str  # how Flua introduces the one word she teaches
    # A two-word "subject + verb" has one word to anchor the edit: only an inflection passes.
    inflection: Callable[[str, str, str], bool]  # the subject, then the verb he said and the corrected one
    private: re.Pattern[str] | None = None
    same_when_spoken: Callable[[str], str] = str
    foreign: frozenset[str] = frozenset()  # words of the learner's own language, never praised nor taught as the course's
    foreign_spelling: re.Pattern[str] | None = None
    foreign_use: Callable[[str], bool] = lambda _text: False  # a word of both languages, used as his own
    names: frozenset[str] = frozenset()  # countries and languages: a capital that is no person's name
    # A word that looks like a denial and is not: "trabajo no centro" → "en el centro".
    no_denial: tuple[tuple[str, ...], tuple[str, ...]] | None = None
    rewrite: Callable[[str, str], bool] = lambda _said, _natural: False  # a whole pattern no one-word edit repairs
    ambiguous: Callable[[str, list[str], int], bool] = lambda _question, _options, _answer: False
    full: Callable[[str], str] = str  # the phrase without contractions, to compare word by word
    lesson: re.Pattern[str] = _LESSON
    not_a_lesson: re.Pattern[str] = _NOT_A_LESSON
    warning: re.Pattern[str] = _WARNING
    who: Mapping[str, str] = field(default_factory=lambda: _WHO)


_CUES = r"correction|small fix|correção|pequeno ajuste|say|use|diga|dizemos|em inglês é|in english is"
_PRACTISE = "Pratique a correção em uma frase sobre o seu dia."
_GO_ON = "No próximo Plantão, conte mais detalhes sobre este assunto."
_RULES = {
    "en": _Rules(
        _INSTRUCTIONS, _STARTS, _SENTENCE, re.compile(r"[a-z]{2,32}[.!]?"), _NEGATION, _supported_en_edit, _PRACTISE,
        _GO_ON, _CUES,
        lambda _subject, old, new: new.removesuffix("s") == old or old.removesuffix("s") == new,
        full=lambda text: _CONTRACTION.sub(lambda m: _CONTRACTIONS[m[0]], text),
    ),
    "es": _Rules(
        _ES_INSTRUCTIONS,
        frozenset(map(_without_written_accents, _ES_STARTS)).union(
            *_ES_FORMS, *(tense for verb in _ES_VERBS for tense in verb)),
        _ES_SENTENCE, _ES_WORD, _ES_NEGATION, _supported_es_edit, _PRACTISE, _GO_ON,
        r"corrección|pequeño ajuste|di|usa|use|decimos|se dice|em espanhol é|en español es|diga|lo correcto es|o correto é",
        lambda subject, old, new: _supported_es_edit([old], [new], [subject], []) and new not in _ES_GRAMMAR,
        private=_ES_PRIVATE, same_when_spoken=_without_written_accents,
        # "o", "os", "da" and "das" are Spanish too.
        foreign=_ES_ONLY_PORTUGUESE - {"o", "os", "da", "das"} | {"gosto", "gosta"} | _ENGLISH, foreign_spelling=_ES_NEVER_SPELT,
        foreign_use=_es_foreign_use, names=_ES_NAMES, no_denial=(("no",), ("en", "el")),
        rewrite=_es_likes, ambiguous=_es_ambiguous,
        lesson=_ES_LESSON, not_a_lesson=_ES_NOT_A_LESSON, warning=_ES_WARNING, who=_ES_WHO,
    ),
    "pt": _Rules(
        _PT_INSTRUCTIONS, _PT_STARTS, _PT_SENTENCE, re.compile(r"[a-záàâãéêíóôõúç]{2,32}[.!]?"), _PT_NEGATION,
        _supported_pt_edit, "Practice the correction in a sentence about your day.",
        "Tell Flua more about this topic in your next session.", _CUES,
        lambda _subject, old, new: _supported_pt_edit([old], [new], [], []) and new not in _PT_GRAMMAR,
    ),
}


def _span(old: list[str], new: list[str]) -> tuple[int, int]:
    """How many words both phrases share at the start and at the end: what is left between is the edit."""
    prefix = 0
    while prefix < min(len(old), len(new)) and old[prefix] == new[prefix]:
        prefix += 1
    suffix = 0
    while suffix < min(len(old), len(new)) - prefix and old[-1 - suffix] == new[-1 - suffix]:
        suffix += 1
    return prefix, suffix


def _foreign(text: str, rules: _Rules) -> bool:
    """It has a word of the learner's own language."""
    return bool(rules.foreign & set(text.split()) or rules.foreign_use(text)
                or rules.foreign_spelling and rules.foreign_spelling.search(text))


def _same_polarity(said: str, natural: str, rules: _Rules) -> bool:
    if bool(rules.negation.search(said)) == bool(rules.negation.search(natural)):
        return True
    old, new = said.split(), natural.split()
    prefix, suffix = _span(old, new)
    return (tuple(old[prefix:len(old) - suffix]), tuple(new[prefix:len(new) - suffix])) == rules.no_denial


def _warned_against(reply: str, natural: str, rules: _Rules) -> bool:
    """She gave it as the wrong form ("nunca diga 'eu vai'"). Without quotes, the next cue starts another phrase:
    "no se dice voy viajar, se dice voy a viajar"."""
    cues = list(rules.lesson.finditer(reply))

    def warned(cue: re.Match[str], after: re.Match[str] | None) -> str:
        quoted = reply[cue.start(1) - 1] in "\"“'‘"
        return _words(cue[1] if quoted or not after else reply[cue.start(1):min(cue.end(1), after.start())])

    return any(_contains(warned(cue, after), natural)
               for cue, after in zip_longest(cues, cues[1:]) if rules.warning.search(reply[:cue.start()]))


def _lessons(reply: str, rules: _Rules) -> list[str]:
    return [_words(cue[1]) for cue in rules.lesson.finditer(reply)
            if not rules.not_a_lesson.search(reply[:cue.start()])]


def _heard_edit(line: str, reply: str, draft: CorrectionDraft, said: str, natural: str, rules: _Rules) -> bool:
    """Flua taught the change, whole or only the part that changes ("say 'as a full stack engineer'"), and the model
    wrote the learner's sentence with it. The changed words must be in what she taught, next to a word they keep."""
    if (_private(line, rules) or not rules.sentence.fullmatch(draft.said) or not rules.sentence.fullmatch(draft.natural)
            or not _same_polarity(said, natural, rules)):
        return False
    old, new = said.split(), natural.split()
    prefix, suffix = _span(old, new)
    end = len(new) - suffix
    before, after = old[prefix:len(old) - suffix], new[prefix:end]
    if prefix + suffix < 2 or not after or max(len(before), len(after)) > 3:
        return False

    def who_and_how_many(words: list[str]) -> set[str]:
        return {rules.who.get(w, w) for w in words if w in rules.who or w.isdigit()}

    if who_and_how_many(before) != who_and_how_many(after):
        return False
    parts = [new[prefix - 1:end] if prefix else [], new[prefix:end + 1] if suffix else []]
    return any(_contains(lesson, " ".join(part)) for lesson in _lessons(reply, rules) for part in parts)


def _safe_revision(line: str, draft: CorrectionDraft, said: str, natural: str, rules: _Rules) -> bool:
    too_long = max(len(said.split()), len(natural.split())) > 20
    said, natural = rules.full(said), rules.full(natural)
    old, new = said.split(), natural.split()
    if (not old or not new or rules.same_when_spoken(old[0]) not in rules.starts
            or rules.same_when_spoken(new[0]) not in rules.starts
            or too_long or _private(line, rules)):
        return False
    if not rules.sentence.fullmatch(draft.said) or not rules.sentence.fullmatch(draft.natural):
        return False
    if not _same_polarity(said, natural, rules):
        return False
    if rules.rewrite(said, natural):
        return True
    prefix, suffix = _span(old, new)
    shared = prefix + suffix
    removed, added = len(old) - shared, len(new) - shared
    if shared == 1 and len(old) == len(new) == 2 and prefix == 1:
        # A short subject + verb is common for beginners. Only an inflection is safe with one anchor.
        return rules.inflection(old[0], old[1], new[1])
    if max(removed, added) > 2 or shared < 2:
        return False
    before, after = old[prefix:prefix + removed], new[prefix:prefix + added]
    if not rules.supported(before, after, new[:prefix], new[prefix + added:]):
        return False
    # A change must teach the option being tested, not add unrelated data at the end of the phrase.
    target = rules.full(_words(draft.exercise.options[draft.exercise.answer]))
    inserted = " ".join(new[prefix:prefix + added])
    if added and not _contains(target, inserted):
        return False
    return bool(removed or (suffix and added))


def _exercise(draft: CorrectionDraft, said: str, natural: str, rules: _Rules) -> PlantaoExercise | None:
    """Check the target against both quotes. Fall back to cloze practice on the original correction."""
    exercise = draft.exercise
    options = [_words(option) for option in exercise.options]
    target = options[exercise.answer]
    if (not all(options) or len(set(options)) != 3 or not _contains(natural, target)
            or _contains(said, target) or _personal(draft.tip)
            or any(_private(option, rules) for option in exercise.options)):
        return None
    question = exercise.question
    context = _words(question).split()
    if (not _private(question, rules) and not _foreign(_words(question), rules) and question.count("_") == 3 and re.search(r"(?<!\w)___(?!\w)", question)
            and len(context) >= 2 and set(context).difference(natural.split())
            and not _contains(" ".join(context), target)
            and not rules.ambiguous(question, options, exercise.answer)):
        return exercise

    # Never manufacture a new example or a set of distractors for a broken exercise.
    original, replacements = re.subn(
        rf"(?<!\w){re.escape(exercise.options[exercise.answer])}(?!\w)", "___", draft.natural,
        flags=re.IGNORECASE,
    )
    if (replacements == 1 and len(_words(original).split()) >= 2 and original.count("_") == 3
            and not rules.ambiguous(original, options, exercise.answer)):
        return exercise.model_copy(update={"question": original})
    return None


def _taught_word(reply: str, word: str, rules: _Rules) -> bool:
    # Exclude words that only occur in the announcement or follow-up question.
    return bool(re.search(
        rf"""\b(?:{rules.cues})[:.!]?\s+['"“‘]?{re.escape(word)}(?=$|['"”’.,!])""", reply, re.IGNORECASE,
    ))


def _clip(text: object) -> object:
    """The provider does not enforce the length it was asked for; a long tip must not cost the correction."""
    if not isinstance(text, str) or len(text.strip()) <= _TIP_CAP:
        return text
    return text.strip()[:_TIP_CAP - 1].rsplit(" ", 1)[0] + "…"


def _checked(
    item: object, turns: list[PlantaoTurn], words: list[str], learner: dict[int, str], seen: set[str], rules: _Rules,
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
    if rules.same_when_spoken(said) == rules.same_when_spoken(natural) or natural in seen:
        return "repeated"
    if not _safe_quote(draft.said, rules) or not _safe_quote(draft.natural, rules):
        return "unsafe_quote"
    if _foreign(natural, rules):
        return "foreign"  # he would hear and copy it
    single_word = len(natural.split()) < 2
    # Only use a single word if Flua explicitly taught it, the exercise targets
    # that word, and the learner provided the surrounding context.
    if single_word and (
        source != "spoken" or draft.category != "vocabulary" or len(said.split()) < 3
        or not rules.word.fullmatch(draft.natural)
        or natural != _words(draft.exercise.options[draft.exercise.answer])
    ):
        return "single_word"
    lines = [i for i, line in learner.items() if _contains(line, said) and not _contains(line, natural)]
    if not lines:
        return "not_said"

    def grounded(i: int) -> bool:
        reply = turns[i + 1].text if i + 1 < len(turns) and turns[i + 1].speaker == "flua" else ""
        heard = words[i + 1] if reply else ""
        if _warned_against(reply, natural, rules):
            return False
        if single_word:
            return bool(_NOTE.search(reply)) and _contains(heard, natural) and _taught_word(reply, natural, rules)
        return (bool(_NOTE.search(reply)) and _contains(heard, natural)
                or _heard_edit(turns[i].text, reply, draft, said, natural, rules)
                or _safe_revision(turns[i].text, draft, said, natural, rules))

    match = next((i for i in lines if grounded(i)), None)
    if match is None:
        return "unsupported_edit"
    exercise = _exercise(draft, said, natural, rules)
    if not exercise:
        return "exercise"
    return match, draft.model_copy(update={"exercise": exercise})


def withheld(turns: list[PlantaoTurn]) -> bool:
    """The learner showed distress, or Flua gave the hotline: no summary is kept and no assessment is made, however many
    times they are asked for. In every course, whatever the language of the line."""
    return any(
        bool(_DISTRESS.search(turn.text.replace("’", "'"))) if turn.speaker == "learner" else _gives_hotline(turn.text)
        for turn in turns
    )


def assess(
    raw: dict, turns: list[PlantaoTurn], user_id: str, session_id: str, language: str = "en",
) -> PlantaoAssessment | None:
    """Check each quote or local edit against the request window. Discard bad examples individually."""
    rules = _RULES[language]
    if (not isinstance(raw, dict) or not isinstance(raw.get("corrections"), list)
            or not raw["corrections"] and not {"highlight", "nextStep"} <= raw.keys()):
        logger.info("plantao assessment: session=%s shown=False refused=malformed", session_id)
        return None
    if withheld(turns):  # never logged: the session would tie the account to it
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
        result = _checked(item, turns, words, learner, seen, rules)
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
            if (_safe_quote(candidate.phrase, rules) and not _personal(candidate.tip)
                    and not _foreign(phrase, rules)
                    and any(turn.speaker == "learner" and _contains(words[i], phrase) for i, turn in enumerate(turns))
                    and not any(_contains(phrase, _words(item.said)) or _contains(_words(item.said), phrase)
                                for item in corrections)):
                highlight = candidate
        except (AttributeError, TypeError, ValidationError):
            pass
    return PlantaoAssessment(
        highlight=highlight, nextStep=next_step or (rules.fallback if corrections else rules.go_on),
        corrections=corrections,
    )
