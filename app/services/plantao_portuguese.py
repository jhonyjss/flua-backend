"""Brazilian Portuguese A1 cards for purchase challenges. Answers stay on the server."""

# The first option is the answer only before _deck randomizes the options.
_CARDS = (
    ("Say where you are from.", "Eu ___ do Canadá.", "sou", "é", "somos",
     "Use sou with eu when you say where you are from."),
    ("Ask for a coffee.", "Eu ___ um café, por favor.", "quero", "quer", "queremos",
     "Eu quero means I want. Por favor makes the request more polite."),
    ("Say that you like music.", "Eu gosto ___ música.", "de", "em", "para",
     "Use gostar de before the thing you like."),
    ("Say how old you are.", "Eu ___ vinte anos.", "tenho", "sou", "estou",
     "Portuguese uses ter for age. Eu tenho vinte anos means I am twenty."),
    ("Ask where the bathroom is.", "___ fica o banheiro?", "Onde", "Quem", "Quando",
     "Onde asks about a place. Quem asks about a person."),
    ("Greet a friend in the morning.", "Bom ___!", "dia", "tarde", "noite",
     "Bom dia is a morning greeting. Use boa tarde in the afternoon."),
    ("Ask the price of this book.", "___ custa este livro?", "Quanto", "Onde", "Quem",
     "Quanto custa means how much does it cost."),
    ("Say you live in Brazil.", "Eu moro ___ Brasil.", "no", "na", "nos",
     "Brasil takes the article o. Combine em and o to get no."),
    ("Talk about a trip tomorrow.", "___ vou viajar.", "Amanhã", "Ontem", "Agora",
     "Amanhã means tomorrow. Ontem means yesterday."),
    ("Say that we speak English.", "Nós ___ inglês.", "falamos", "falam", "fala",
     "Use falamos with nós. The -mos ending marks the first person plural."),
    ("Choose the word for water.", "Quero um copo de ___.", "água", "leite", "suco",
     "Água is water. Um copo de água is a glass of water."),
    ("Say the bags are heavy.", "As malas estão ___.", "pesadas", "pesada", "pesados",
     "Pesadas agrees with malas, a feminine plural noun."),
    ("Ask a friend how they are.", "___ você está?", "Como", "Quanto", "Quem",
     "Como means how. Como você está is a common greeting."),
    ("Say your train leaves at two.", "Meu trem sai ___ duas.", "às", "ao", "aos",
     "Use às with plural hours, as in às duas."),
    ("Say you are hungry.", "Estou com ___.", "fome", "sede", "sono",
     "Estou com fome means I am hungry. Sede means thirst."),
    ("Say you are going to the beach.", "Eu ___ à praia.", "vou", "vai", "vamos",
     "Vou is the eu form of ir, to go."),
    ("Order two bottles of water.", "___ garrafas de água, por favor.", "Duas", "Dois", "Uma",
     "Garrafas is feminine and plural, so use duas for two."),
    ("Ask for the bill at a restaurant.", "A ___, por favor.", "conta", "mesa", "cadeira",
     "A conta is the bill. A mesa is the table."),
    ("Say the keys are here.", "As chaves ___ aqui.", "estão", "está", "estamos",
     "Use estão for the location of more than one object."),
    ("Ask who is calling.", "___ está falando?", "Quem", "Onde", "Quanto",
     "Quem means who. Quem está falando is common on the phone."),
)


def portuguese_cards() -> list[dict]:
    return [
        {"prompt": prompt, "sentence": sentence, "options": [answer, b, c], "correct": 0,
         "explanation": explanation}
        for prompt, sentence, answer, b, c, explanation in _CARDS
    ]


# An already-open challenge or due review is returned by the database in its original language.
PORTUGUESE_PROMPTS = frozenset(card[0] for card in _CARDS)
