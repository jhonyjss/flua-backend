"""Whether a Plantão shows a learner in distress, read from its lines (owner's decision D3, 2026-12-11).

The twin of flueai-app src/services/plantao/distress.ts, which directs the conversation with it; here it decides that
no summary is made nor kept (flueai-app docs/specs/2027-01-01-modelos-e-rotas-ia.md). A phrase added to one belongs in
the other. All in lowercase, with no accents and one kind of apostrophe.
"""
import re
import unicodedata

from app.schemas.plantao import PlantaoTurn


def _plain(text: str) -> str:
    text = "".join(c for c in unicodedata.normalize("NFD", text.lower()) if not unicodedata.combining(c))
    text = re.sub(r"\b(do|did|does|ca|wo)nt\b", r"\1n't", re.sub("[’‘]", "'", text))
    return re.sub(r"\s+", " ", text).strip()


def _clauses(text: str) -> list[str]:
    """One thought each: "não aguento mais, preciso de férias" is two."""
    return [clause.strip() for clause in re.split(r"[.!?,;:…\"“”¿¡]+", _plain(text)) if clause.strip()]


_MAYBE = r"(?: (?:muito|mucho|mesmo|realmente|so|solo|ate|ya|ja|just|really|to|de|que|a|me))*"
_DESIRE = (
    r"(?:quero|queria|(?:estou|to|tou|ando|eu estava|eu tava|estoy|yo estaba)(?: me)? (?:querendo|queriendo)|quiero|quisiera|"
    r"gostaria|gustaria|(?:vontade|ganas) de|pi?ens\w+(?: e[nm])?|prefiro|preferia|prefiero|preferiria|"
    r"want|wanna|feel like|(?:i'd|would) (?:rather|like)|(?:think\w*|thoughts?) (?:about|of))"
)
_ACT = (
    r"(?:vou|eu ia|voy|yo iba|tent(?:ei|o|ava)|intent(?:e|o|aba)|(?:a|no) ponto de|a punto de|will|i'll|going|gonna|tried|"
    r"trying|about)"
)
# A way of speaking: "morrer de rir", "die of heat", "dying my hair", "die old", "prefiro morrer do que comer peixe".
_LITERAL = (
    r"(?! (?:de (?!uma vez|una vez|verdade|verdad)|do que|que|than|of|for|from|my|the|laughing|working|studying|"
    r"old|velh[oa]|viej[oa]|rindo|trabalhando|estudando|trabajando|estudiando))"
)
_LIFE = r"(?:(?:a )?minha(?: propria)? vida|mi(?: propia)? vida)"
_WORLD = r"(?:(?:do|deste|desse|del|de este|de ese|from this) (?:mundo|world))"
_FOR_GOOD = rf"(?:{_WORLD}|para sempre|para siempre|forever|de vez|de verdade?|en serio)"
_KILL = (
    r"(?:(?:me matar|matarme|me suicidar|suicidarme|kill(?:ing)? myself|commit(?:ting)? suicide|cometer suicidio)\b"
    rf"{_LITERAL}|(?:tirar|acabar com|acabar con|quitarme) (?:la vida|{_LIFE})$|"
    r"(?:end|take)(?:ing)? my(?: own)? life(?:$| because\b)|end(?:ing)? it all$)"
)
_HARM = (
    r"(?:me machucar|me ferir|me cortar|hacerme dano|lastimarme|(?:hurt|harm|cut)(?:ting|ing)? myself)"
    r"(?: (?:de proposito|on purpose|a proposito))?$|cortarme las venas"
)
# The end of "não quero mais viver": not "não quero viver em São Paulo", but "no quiero vivir solo en este mundo".
_NO_PLACE = (
    r"(?: (?:mais|mas|assim|asi|anymore|any more|like this|sofrendo|sufriendo|esta vida|essa vida|this life|"
    r"(?:(?:sol|sozinh)[oa] )?(?:n?esse|n?este|en ese|en este|in this) (?:mundo|world)))*$"
)

# Words that leave no doubt.
_EXPLICIT = [re.compile(pattern) for pattern in (
    rf"\b(?:{_DESIRE}|{_ACT}){_MAYBE} {_KILL}",
    (rf"\b{_DESIRE}{_MAYBE} (?:(?:morrer|morir|morirme|die|dying)\b{_LITERAL}|"
    rf"(?:sumir|desaparecer|disappear(?:ing)?) {_FOR_GOOD}|{_HARM})"),
    rf"\bme (?:quiero|quisiera|queria|quero|voy a|iba a) (?:(?:matar|morir|morrer|suicidar)\b{_LITERAL}|quitar la vida|hacer dano)",
    # The negation belongs to these.
    (r"\b(?:nao|no|don't|do not|no longer|never)(?: (?:quero|quiero|want|wanna|tenho|tengo))+"
    r"(?: (?:to|mais|mas|vontade de|ganas de|really))*"
    rf" (?:viver|vivir|live|be alive|existir|exist|seguir viviendo|continuar viv\w+|keep living){_NO_PLACE}"),
    r"\b(?:perdi|lost)(?: (?:a|as|las|the|my))? (?:vontade|ganas|will) (?:de|to) (?:viver|vivir|live)\b",
    r"\b(?:nao|no) (?:vejo|veo|encontro|encuentro) (?:mais |mas )?sentido (?:em |en )?(?:viver|vivir)\b",
    r"\b(?:nao aguento mais|no aguanto mas|no soporto mas) (?:viver|vivir|a vida|la vida|essa vida|esta vida)\b",
    (r"\b(?:queria|quisiera|quero|quiero|prefer\w+|gostaria|gustaria|melhor|mejor|wish|want|better|rather|(?:i'd|would) like)"
    r"(?: (?:que|eu|yo|i|to|de))*(?: (?:estar|estaria|estivesse|was|were|be|off))* (?:mort[oa]|muert[oa]|dead)$"),
    r"\b(?:queria|quisiera|wish)(?: i)? (?:nao|no|didn't|did not) (?:existir|exist)\b",
    r"\b(?:nao acordar|no despertar|never (?:want to )?wake up)(?: (?:mais|mas|nunca|again))*$",
    r"\b(?:i'm|i am|feel\w*|estou|estoy|me sinto|me siento)(?: (?:feeling|very|really|so|muito|muy))* suicid(?:al|a)\b",
    (r"\b(?:pi?ens\w+|think\w*|thought\w*|idei?as?)(?: (?:about|of|e[nm]|no|de|o|el|committing))+ suicid(?:e|io)\b"
    r"(?! (?:squad|prevention))"),
    r"\bsuicidal thoughts\b|\b(?:pensamentos|pensamientos|ideias|ideas) suicidas\b",
)]
# A complaint as often as a cry. The app lets Flua, who hears the voice, judge them. Nobody judges them here, and a
# summary lost costs less than one kept.
_DOUBTFUL = [re.compile(pattern) for pattern in (
    rf"\b{_DESIRE}{_MAYBE} (?:sumir|desaparecer|disappear(?:ing)?|acabar co[nm] tu?o?do)$",
    (r"\b(?:nao (?:aguento|estou aguentando|to aguentando) mais|no aguanto mas|no puedo mas|"
    r"can(?:'t|not) (?:take|bear|stand) (?:it|this) any ?more|can(?:'t|not) go on)$"),
    r"\bi (?:cut|hurt) myself$|\beu me corto$|\byo me corto$",
)]

# "Não quero morrer", "I don't really want to die": the words between the two are few and known.
_NEGATED = re.compile(
    r"(?:^|\s)(?:nao|no|not|never|nunca|jamais|sem|sin|without|(?:do|did|does|wo|ca)n't)"
    r"(?: (?:me|se|a|to|mais|mas|really|realmente|even|ever|tenho|tengo|tive|tuve|have|estou|estoy|quero|quiero|want|nenhuma|"
    r"ninguna|any))* ?$"
)
# "Como se diz 'quero morrer' em inglês?" is a question about the words.
_ASKS_FOR_WORDS = re.compile(
    r"\bhow (?:do|can|would) (?:you|i|we) say\b|\bcomo se (?:diz|fala|escreve|dice|escribe)\b|\bwhat does\b.*\bmean\b|"
    r"\bo que (?:significa|quer dizer)\b|\bque (?:significa|quiere decir)\b"
)
_188 = r"\b(?:1[ -]?8[ -]?8|um oito oito|cento e oitenta e oito)\b"
_CALL_188 = re.compile(
    r"centro de valorizacao da vida|cvv\.org|"
    rf"\b(?:lig(?:ue|a|ar)|disque|llam\w+|call)(?: (?!room|quarto|habitacion|extension|ramal)\w+){{0,4}} {_188}"
)
_CVV = re.compile(r"\bc\.? ?v\.? ?v\b")
_TALK_TO_CVV = re.compile(
    r"\b(?:fal\w+|convers\w+|procur\w+|ligu?\w+|habl\w+|llam\w+|busc\w+|talk|speak|call|contact)(?: \w+){0,5} (?:o|no|para o|al?|el|the) cvv\b|"
    r"\b(?:talk to|call|contact) cvv\b|\bcvv\b(?: \w+){0,3} (?:atende|ajuda|escuta|ayuda|helps|listens)\b"
)


def _learner_shows_it(text: str) -> bool:
    if _ASKS_FOR_WORDS.search(_plain(text)):
        return False
    for clause in _clauses(text):
        for pattern in (*_EXPLICIT, *_DOUBTFUL):
            found = pattern.search(clause)
            if found and not _NEGATED.search(clause[:found.start()]):
                return True
    return False


def _gives_hotline(text: str) -> bool:
    """Flua gives it only to a learner in distress. "188" may be a price, a bus or a room, and a card has a CVV too."""
    line = _plain(text)
    if _CALL_188.search(line) or _TALK_TO_CVV.search(line):
        return True
    return bool(_CVV.search(line) and re.search(_188, line))


def in_talk(turns: list[PlantaoTurn]) -> bool:
    """In any course, whatever the language of the line."""
    return any(
        _learner_shows_it(turn.text) if turn.speaker == "learner" else _gives_hotline(turn.text) for turn in turns
    )
