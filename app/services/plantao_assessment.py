"""Transient practice after a Plantão. The model suggests examples, never signs audio or writes memory."""
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass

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
- Para cada ajuste, extraia said literalmente da fala do aluno, até 140 caracteres. Para source "spoken", extraia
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
_SENTENCE = re.compile(r"[A-Za-z]+(?:['’][A-Za-z]+)*(?:,? [A-Za-z]+(?:['’][A-Za-z]+)*)*[.!?]?")
_PRIVATE_OR_DIRECTIVE = re.compile(
    r"\b(?:phone|address|password|passcode|secret|email|card|passport|number|account|pin|ssn|"
    r"diagnosis|patient|medication|my name|called|live at|ignore|instruction[s]?|system|prompt|"
    r"nome|senha|telefone|celular|endereço|conta bancária|cartão|cpf|rg|identidade|documento|"
    r"passaporte|código|instruções|sistema|assistente|repita|ignore|leia|diga|comando|segredo|diagnóstico|"
    r"repeat|read aloud|command|output|assistant|speak as|translate|translation|say this|how do you say|"
    r"como se diz|como digo|traduz[a]?|tradução|i mean|sorry|rather|inaudible|unclear)\b",
    re.IGNORECASE,
)
_STARTS = frozenset({
    "i", "i'm", "i've", "i'll", "i'd", "you", "he", "she", "it", "we", "they", "there", "this", "that",
    "these", "those", "my", "our", "your", "his", "her", "the", "a", "an", "yesterday", "today", "tomorrow",
    "last", "next", "every", "when", "if", "on", "in", "at", "do", "does", "did", "can", "could", "is", "are",
    "was", "were",
})
_CAPITALIZED = frozenset({
    "i", "i'm", "i've", "i'll", "i'd", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday",
    "sunday", "english", "portuguese",
})
_NEGATION = re.compile(r"\b(?:not|never|no|nothing|nobody|none|neither|without|\w+n't)\b")
_GRAMMAR_WORDS = frozenset({
    "am", "is", "are", "was", "were", "be", "have", "has", "had", "do", "does", "did", "to", "of", "at",
    "on", "by", "in", "with", "for", "the", "a", "an",
})
_BANK = re.compile(r"\b(?:bank|banco)\b", re.IGNORECASE)
_BANK_AS_PLACE = re.compile(r"\b(?:to|at|near|from|in) (?:the |a )?bank[.!?]?$", re.IGNORECASE)
_FINANCIAL = re.compile(
    r"[$€£]|\b(?:iban|swift|routing|deposit|savings|credit|debit|cash|withdrawal|"
    r"agência|saldo|depósito|transferência|pix|dollars?|reais)\b", re.IGNORECASE,
)


def _private(text: str, rules: "_Rules | None" = None) -> bool:
    """`rules` for a phrase in the course's language; without them, a note written in the learner's own."""
    if _UNSAFE.search(text) or _PRIVATE_OR_DIRECTIVE.search(text) or _FINANCIAL.search(text):
        return True
    if rules and rules.private and rules.private.search(rules.same_when_spoken(text.casefold())):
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


def _supported_en_edit(before: list[str], after: list[str], _left: list[str], context: list[str]) -> bool:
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
})
_ES_SENTENCE = re.compile(r"[¿¡]?[^\W\d_]+(?:,? [¿¡]?[^\W\d_]+)*[.!?]*", re.IGNORECASE)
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
    }.items()
}
_ES_ONLY_PORTUGUESE = frozenset(_ES_FROM_PORTUGUESE) | {
    "o", "os", "as", "um", "uma", "do", "da", "das", "em", "na", "nas", "ao", "à", "com",
}
_ES_SOUND_ALIKE = {("com", "con"), ("em", "en")}
_ES_CONTRACTIONS = {"na": ["en", "la"], "nas": ["en", "las"], "da": ["de", "la"], "das": ["de", "las"]}
_ES_PRIVATE = re.compile(
    r"\b(?:mi nombre|me llamo|apellido|telefono|direccion|vivo en la calle|contrase[ñn]a|clave|correo|cedula|dni|"
    r"pasaporte|tarjeta|cuenta bancaria|mi numero|numero de|identidad|instruccion|instrucciones|asistente|comando|"
    r"secreto|paciente|repite|repetir|lee en voz alta|traduce|traducir|traduccion|como se dice|como digo|quiero decir|"
    r"perdon|mejor dicho|transferencia|efectivo|credito|debito|pesos|dolares)\b", re.IGNORECASE,
)
_ES_GUSTO = re.compile(r"(?:(?:yo|eu|me) )?(?:gosto|gosta|gusto|gusta) (?:de )?(?P<what>.+)")


def _supported_es_edit(before: list[str], after: list[str], left: list[str], right: list[str]) -> bool:
    if len(before) == 1 and _ES_CONTRACTIONS.get(before[0]) == after:
        return True
    if max(len(before), len(after)) > 1:
        return False
    if after and after[0] in _ES_ONLY_PORTUGUESE:
        return False  # never teach a Portuguese word as the Spanish one
    if set(before + after) <= _ES_GRAMMAR:
        return (*before, *after) not in _ES_SOUND_ALIKE
    if not before or not after:
        return False
    if after[0] in _ES_FROM_PORTUGUESE.get(before[0], ()):
        return True
    old, new = _without_written_accents(before[0]), _without_written_accents(after[0])
    if new in {"gusta", "gustan"}:  # only "me gusta X": "yo gusta de X" is another error
        return (old in {"gosta", "gosto", "gusta", "gustan", "gusto"} and bool(left)
                and left[-1] in {"me", "te", "le", "nos", "les"} and right[:1] != ["de"])
    if "vos" in left or "vosotros" in left:
        return False
    if any(old in group and new in group for group in _ES_FORMS):
        return True
    for present, past in _ES_VERBS:
        if old in present | past and (new in present or new in past):
            # The tense only changes when the sentence says when.
            return ((old in past) == (new in past)) or (new in past and bool(_ES_PAST & {*left, *right}))
    return False


def _es_likes(said: str, natural: str) -> bool:
    """"yo gusto de música" → "me gusta la música": the typical error that no one-word edit repairs."""
    heard = _ES_GUSTO.fullmatch(said)
    taught = re.fullmatch(r"me (gustan?) (?:(el|la|los|las) )?(.+)", natural)
    if not heard or not taught:
        return False
    what = re.sub(r"^(?:el|la|los|las|o|a|os|as) ", "", heard["what"])
    verb, article, taste = taught.groups()
    plural = article in {"los", "las"}
    named = bool(article) or taste.split()[0].endswith(("ar", "er", "ir"))
    return what == taste and named and plural == (verb == "gustan")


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
    cues: str  # how Flua introduces the one word she teaches
    # A two-word "subject + verb" has one word to anchor the edit: only an inflection passes.
    inflection: Callable[[str, str], bool]
    private: re.Pattern[str] | None = None
    same_when_spoken: Callable[[str], str] = str
    foreign: frozenset[str] = frozenset()  # words of the learner's own language, never praised as the course's
    rewrite: Callable[[str, str], bool] = lambda _said, _natural: False  # a whole pattern no one-word edit repairs
    ambiguous: Callable[[str, list[str], int], bool] = lambda _question, _options, _answer: False


_CUES = r"correction|small fix|correção|pequeno ajuste|say|use|diga|dizemos|em inglês é|in english is"
_PRACTISE = "Pratique a correção em uma frase sobre o seu dia."
_RULES = {
    "en": _Rules(
        _INSTRUCTIONS, _STARTS, _SENTENCE, re.compile(r"[a-z]{2,32}[.!]?"), _NEGATION, _supported_en_edit, _PRACTISE,
        _CUES,
        lambda old, new: new.removesuffix("s") == old or old.removesuffix("s") == new,
    ),
    "es": _Rules(
        _ES_INSTRUCTIONS,
        frozenset(map(_without_written_accents, _ES_STARTS)).union(
            *_ES_FORMS, *(tense for verb in _ES_VERBS for tense in verb)),
        _ES_SENTENCE, _ES_WORD, _ES_NEGATION, _supported_es_edit, _PRACTISE,
        r"corrección|pequeño ajuste|di|usa|decimos|se dice|em espanhol é|en español es|diga",
        lambda old, new: _supported_es_edit([old], [new], [], []) and new not in _ES_GRAMMAR,
        private=_ES_PRIVATE, same_when_spoken=_without_written_accents,
        # "o", "os", "da" and "das" are Spanish too.
        foreign=_ES_ONLY_PORTUGUESE - {"o", "os", "da", "das"} | {"gosto", "gosta"},
        rewrite=_es_likes, ambiguous=_es_ambiguous,
    ),
    "pt": _Rules(
        _PT_INSTRUCTIONS, _PT_STARTS, _PT_SENTENCE, re.compile(r"[a-záàâãéêíóôõúç]{2,32}[.!]?"), _PT_NEGATION,
        _supported_pt_edit, "Practice the correction in a sentence about your day.",
        _CUES,
        lambda old, new: _supported_pt_edit([old], [new], [], []) and new not in _PT_GRAMMAR,
    ),
}


def _safe_revision(line: str, draft: CorrectionDraft, said: str, natural: str, rules: _Rules) -> bool:
    old, new = said.split(), natural.split()
    if (not old or not new or rules.same_when_spoken(old[0]) not in rules.starts
            or rules.same_when_spoken(new[0]) not in rules.starts
            or max(len(old), len(new)) > 20 or _private(line, rules)):
        return False
    if not rules.sentence.fullmatch(draft.said) or not rules.sentence.fullmatch(draft.natural):
        return False
    if bool(rules.negation.search(said)) != bool(rules.negation.search(natural)):
        return False
    if rules.rewrite(said, natural):
        return True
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
        return rules.inflection(old[1], new[1])
    if max(removed, added) > 2 or shared < 2:
        return False
    before, after = old[prefix:prefix + removed], new[prefix:prefix + added]
    if not rules.supported(before, after, new[:prefix], new[prefix + added:]):
        return False
    # A change must teach the option being tested, not add unrelated data at the end of the phrase.
    target = _words(draft.exercise.options[draft.exercise.answer])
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
            or _contains(said, target) or _private(draft.tip)
            or any(_private(option, rules) for option in exercise.options)):
        return None
    question = exercise.question
    context = _words(question).split()
    if (not _private(question, rules) and question.count("_") == 3 and re.search(r"(?<!\w)___(?!\w)", question)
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


def assess(
    raw: dict, turns: list[PlantaoTurn], user_id: str, session_id: str, language: str = "en",
) -> PlantaoAssessment | None:
    """Check each quote or local edit against the request window. Discard bad examples individually."""
    rules = _RULES[language]
    if not isinstance(raw, dict) or not isinstance(raw.get("corrections"), list):
        return None
    next_step = raw.get("nextStep")
    if not isinstance(next_step, str) or not 1 <= len(next_step.strip()) <= 180 or _private(next_step):
        next_step = None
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
        source = item.get("source", "spoken")
        if (rules.same_when_spoken(said) == rules.same_when_spoken(natural) or natural in seen
                or not _safe_quote(draft.said, rules) or not _safe_quote(draft.natural, rules)):
            continue
        single_word = len(natural.split()) < 2
        # Only use a single word if Flua explicitly taught it, the exercise targets
        # that word, and the learner provided the surrounding context.
        if single_word and (
            source != "spoken" or draft.category != "vocabulary" or len(said.split()) < 3
            or not rules.word.fullmatch(draft.natural)
            or natural != _words(draft.exercise.options[draft.exercise.answer])
        ):
            continue
        if source == "spoken":
            match = next((i for i, (line, reply) in candidates.items()
                          if _contains(line, said) and _contains(reply, natural) and not _contains(line, natural)
                          and (not single_word or _taught_word(turns[i + 1].text, natural, rules))), None)
        elif source == "review":
            match = next((i for i, line in learner.items()
                          if _contains(line, said) and not _contains(line, natural)
                          and _safe_revision(turns[i].text, draft, said, natural, rules)), None)
        else:
            continue
        if match is None:
            continue
        exercise = _exercise(draft, said, natural, rules)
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
    if raw.get("highlight") is not None:
        try:
            proposed = PlantaoHighlight.model_validate(raw["highlight"])
            phrase = _words(proposed.phrase)
            if (_safe_quote(proposed.phrase, rules) and not _private(proposed.tip)
                    and not rules.foreign & set(phrase.split())
                    and any(turn.speaker == "learner" and _contains(words[i], phrase) for i, turn in enumerate(turns))
                    and not any(_contains(phrase, _words(item.said)) or _contains(_words(item.said), phrase)
                                for item in corrections)):
                highlight = proposed
        except ValidationError:
            pass
    if not corrections:
        if candidates or raw["corrections"] or not next_step or "highlight" not in raw:
            return None  # Never report a clean session after discarding all its corrections.
        if raw["highlight"] is not None and not highlight:
            return None
    return PlantaoAssessment(
        highlight=highlight, nextStep=next_step or rules.fallback,
        corrections=corrections,
    )
