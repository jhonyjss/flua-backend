"""Ceilings for what a client sends to a paid provider (flueai-app docs/specs/2027-01-01-modelos-e-rotas-ia.md)."""
from typing import Annotated

from pydantic import BeforeValidator, Field, StringConstraints

Tag = Annotated[str, StringConstraints(max_length=40)]  # a level, a language
Phrase = Annotated[str, StringConstraints(max_length=500)]
Phrases = Annotated[list[Phrase], Field(max_length=100)]
# It goes into the provider's URL: a language name and nothing else ("en", "pt-BR", "multi").
LANGUAGE_PATTERN = r"^[A-Za-z]{2,5}(-[A-Za-z]{2,4})?$"
LanguageTag = Annotated[str, StringConstraints(pattern=LANGUAGE_PATTERN)]
VoiceId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,64}$")]


def last(count: int) -> BeforeValidator:
    """Keep only the newest `count` items, before reading them: a long class goes on, with no refusal."""
    return BeforeValidator(lambda items: items[-count:] if isinstance(items, list) else items)
