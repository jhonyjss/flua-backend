"""Tokens spent in a run, per model, so each run reports what it cost."""
from collections import defaultdict
from dataclasses import dataclass


@dataclass
class Tokens:
    input: int = 0
    cached: int = 0
    output: int = 0

# US$ per 1M tokens, input and output, read on 2027-01-01 at ai.google.dev/gemini-api/docs/pricing and
# developers.openai.com/api/docs/models/gpt-5.5. Google does not say what part of the input is text (US$ 0.75) or audio
# (US$ 3), nor of the output (US$ 4.50 or US$ 12), so everything counts as audio: the bill may be lower, never higher.
HIGHEST_PRICE = {"gemini-4-live": (3.0, 12.0), "gpt-5.5": (5.0, 30.0)}
# One reply of hers with its verdict, from the tokens of 122 replies (2027-01-01): 8,957 in and 964 out on Gemini, 400 and 137
# in the judge. Low: all the input is text. High: only the 3,800 tokens that Google calls text are.
REPLY_USD = (0.0193, 0.0360)
# The same reply as --max-usd counts it, all at the highest price.
REPLY_HIGHEST_USD = 0.0446


class Usage:
    def __init__(self) -> None:
        self.by_model: dict[str, Tokens] = defaultdict(Tokens)

    def add(self, model: str, usage: dict | None) -> None:
        """Takes a Realtime `response.done` usage or a Responses API usage (same field names)."""
        if not usage:
            return
        tokens = self.by_model[model or "?"]
        tokens.input += usage.get("input_tokens", 0)
        details = usage.get("input_token_details") or usage.get("input_tokens_details") or {}
        tokens.cached += details.get("cached_tokens", 0)
        tokens.output += usage.get("output_tokens", 0)

    def highest_usd(self) -> float:
        return sum((t.input * HIGHEST_PRICE[model][0] + t.output * HIGHEST_PRICE[model][1]) / 1_000_000
                   for model, t in self.by_model.items())

    def lines(self) -> list[str]:
        return [f"  {model:24} entrada {t.input:>9,} (cache {t.cached:,}) · saída {t.output:,}"
                for model, t in sorted(self.by_model.items())]


USAGE = Usage()
