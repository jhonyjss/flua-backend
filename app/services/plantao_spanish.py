"""Spanish A1 cards for purchase challenges, for Brazilians. Answers stay on the server."""

# The first option is the answer only before _deck randomizes the options.
_CARDS = (
    ("Diga de onde você é, em espanhol.", "Yo ___ de Brasil.", "soy", "estoy", "tengo",
     "Use soy, do verbo ser, para dizer de onde você é."),
    ("Peça um café em espanhol.", "Yo ___ un café, por favor.", "quiero", "quiere", "quieren",
     "Com yo, o verbo querer fica quiero."),
    ("Diga em espanhol que você gosta de música.", "___ gusta la música.", "Me", "Yo", "Mi",
     "Em espanhol, a música agrada a você: me gusta. Nunca se diz yo gusto de."),
    ("Diga em espanhol que você tem vinte anos.", "___ veinte años.", "Tengo", "Soy", "Estoy",
     "A idade usa o verbo tener: tengo veinte años."),
    ("Pergunte em espanhol onde fica o banheiro.", "¿___ está el baño?", "Dónde", "Quién", "Cuándo",
     "Dónde pergunta o lugar. Quién pergunta a pessoa."),
    ("Dê bom dia em espanhol.", "Buenos ___.", "días", "tardes", "noches",
     "Buenos días vale de manhã. De tarde, diga buenas tardes."),
    ("Pergunte em espanhol o preço do livro.", "¿___ cuesta este libro?", "Cuánto", "Dónde", "Quién",
     "Cuánto cuesta quer dizer quanto custa."),
    ("Diga em espanhol que a viagem é longa.", "___ viaje es largo.", "El", "La", "Las",
     "Viaje é masculino em espanhol: el viaje. E largo quer dizer longo."),
    ("Conte em espanhol que você vai viajar amanhã.", "___ voy a viajar.", "Mañana", "Ayer", "Anoche",
     "Mañana quer dizer amanhã. Ayer é ontem e anoche é ontem à noite."),
    ("Diga em espanhol que nós falamos espanhol.", "Nosotros ___ español.", "hablamos", "hablan", "habla",
     "Com nosotros, o verbo termina em -mos: hablamos."),
    ("Peça um copo de água em espanhol.", "Un vaso de ___, por favor.", "agua", "leche", "jugo",
     "Vaso é copo. Leche é leite e jugo é suco."),
    ("Diga em espanhol que as malas são pesadas.", "Las maletas son ___.", "pesadas", "pesada", "pesados",
     "Pesadas concorda com maletas, no feminino plural."),
    ("Pergunte em espanhol como um amigo está.", "¿___ estás?", "Cómo", "Cuánto", "Quién",
     "Cómo quer dizer como. ¿Cómo estás? é um cumprimento comum."),
    ("Diga em espanhol que o trem sai às duas.", "El tren sale a ___ dos.", "las", "los", "la",
     "As horas usam las no plural: a las dos."),
    ("Diga em espanhol que você está com fome.", "Tengo ___.", "hambre", "sed", "sueño",
     "Tengo hambre é estou com fome. Sed é sede e sueño é sono."),
    ("Diga em espanhol que você vai à praia.", "Yo ___ a la playa.", "voy", "va", "vamos",
     "Com yo, o verbo ir fica voy."),
    ("Peça duas garrafas de água em espanhol.", "___ botellas de agua, por favor.", "Dos", "Dois", "Duas",
     "Dos serve para o masculino e para o feminino."),
    ("Peça a conta do restaurante em espanhol.", "La ___, por favor.", "cuenta", "mesa", "silla",
     "La cuenta é a conta. Mesa é mesa e silla é cadeira."),
    ("Diga em espanhol que o café está muito bom.", "El café está ___ bueno.", "muy", "mucho", "mucha",
     "Muy vem antes de adjetivo: muy bueno. Mucho acompanha substantivo e verbo."),
    ("Pergunte em espanhol quem fala ao telefone.", "¿___ habla?", "Quién", "Dónde", "Cuánto",
     "Quién quer dizer quem."),
)


def spanish_cards() -> list[dict]:
    return [
        {"prompt": prompt, "sentence": sentence, "options": [answer, b, c], "correct": 0,
         "explanation": explanation}
        for prompt, sentence, answer, b, c, explanation in _CARDS
    ]


# An already-open challenge or due review is returned by the database in its original language.
SPANISH_PROMPTS = frozenset(card[0] for card in _CARDS)
