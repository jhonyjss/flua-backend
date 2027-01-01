"""python -m evals.flua run|audit — see evals/flua/README.md."""
import argparse
import asyncio
import json
import math
import sys
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

from app.core.config import get_settings
from evals.flua import audit as audit_mod
from evals.flua import gemini_session
from evals.flua.cases import CASES
from evals.flua.judge import JudgeError, ask, judge, judge_model
from evals.flua.runner import error_count, regressions, report, run_all, summary
from evals.flua.session import connect
from evals.flua.spanish_cases import SPANISH_GROUPS, acceptance, limit, undecided
from evals.flua.usage import HIGHEST_PRICE, REPLY_HIGHEST_USD, REPLY_USD, USAGE

HERE = Path(__file__).parent
BASELINE = HERE / "baseline.json"
RESULTS = HERE / "results"


def _keys(provider: str = "openai") -> str:
    settings = get_settings()
    needed = [("OPENAI_API_KEY", settings.openai_api_key)]
    if provider == "gemini":
        needed.append(("GEMINI_API_KEY", settings.gemini_api_key))
    if judge_model().startswith("claude"):
        needed.append(("ANTHROPIC_API_KEY", settings.anthropic_api_key))
    missing = [name for name, value in needed if not value]
    if missing:
        sys.exit(f"Defina {' e '.join(missing)} (no ambiente ou no .env do backend).")
    return settings.gemini_api_key if provider == "gemini" else settings.openai_api_key


async def _run(args: argparse.Namespace) -> int:
    gemini = args.provider == "gemini"
    if gemini and args.save_baseline:
        sys.exit("O baseline é da OpenAI: uma rodada no Gemini não o substitui. Compare com --against.")
    if args.save_baseline and (args.case or args.mode or args.language or args.group):
        sys.exit("--save-baseline só com todos os casos: um baseline parcial deixaria os outros sem conferência.")
    cases = [case for case in CASES
             if (not args.case or case["id"] in args.case)
             and (not args.mode or case["request"]["mode"] == args.mode)
             and (not args.language or case["request"].get("language", "en") == args.language)
             and (not args.group or case["id"] in SPANISH_GROUPS[args.group])]
    if not cases:
        sys.exit("Nenhum caso com esses filtros.")
    if gemini and any(case["request"]["mode"] != "plantao" for case in cases):
        sys.exit("No Gemini a avaliação só roda o Plantão: use --language es, --mode plantao ou --case.")
    # Only the owner's two limits judge the Spanish cases, so a settled case stops. A comparison needs every run.
    until = limit if not args.against and all(case["request"].get("language") == "es" for case in cases) else None
    if args.estimate:
        if not gemini or until is None:
            sys.exit("--estimate só para os casos em espanhol no Gemini: os outros não têm custo medido por fala.")
        fewest = sum(next(n for n in range(args.runs + 1) if n / args.runs >= limit(case["id"])) for case in cases)
        most = len(cases) * args.runs
        print(f"{len(cases)} casos · {fewest} a {most} falas se todos passarem, menos se algum reprovar cedo\n"
              f"US$ {fewest * REPLY_USD[0]:.2f} a US$ {most * REPLY_USD[1]:.2f} (Gemini e juiz)\n"
              f"teto que não corta a rodada: --max-usd {math.ceil(most * REPLY_HIGHEST_USD * 10) / 10:.2f}")
        return 0
    if args.max_usd is not None and not (gemini and judge_model() in HIGHEST_PRICE):
        sys.exit("--max-usd só no Gemini com o juiz padrão: dos outros modelos não há preço aqui.")
    api_key = _keys(args.provider)
    dial = gemini_session.connect if gemini else connect

    @asynccontextmanager
    async def open_session(model: str):
        async with dial(model, api_key) as session:
            yield session

    # A judge without credit or with a bad key would lose every judged run: find out before paying for the voice.
    try:
        await ask("Responda apenas: ok.", "ok?", max_tokens=500)
    except JudgeError as err:
        sys.exit(f"O juiz ({judge_model()}) não respondeu: {err}")

    print(f"{len(cases)} casos × {args.runs} rodadas")
    results = await run_all(cases, runs=args.runs, connect=open_session, judge=judge, concurrency=args.concurrency,
                            provider=args.provider, until=until,
                            may_spend=lambda: args.max_usd is None or USAGE.highest_usd() < args.max_usd)
    current = report(results, runs=args.runs)
    current["provider"] = args.provider
    current["stops_early"] = until is not None
    RESULTS.mkdir(exist_ok=True)
    out = RESULTS / f"{datetime.now(UTC):%Y%m%d-%H%M%S}.json"
    out.write_text(json.dumps(current, ensure_ascii=False, indent=2))
    print(summary(current))
    print(f"resultado: {out}")
    print(f"tokens (juiz {judge_model()}):", *USAGE.lines(), sep="\n")
    if args.max_usd is not None:
        print(f"gasto: no máximo US$ {USAGE.highest_usd():.2f}")

    if args.save_baseline and error_count(current):
        sys.exit("Baseline não gravado: há rodadas perdidas por erro da API ou do juiz. Rode de novo.")
    if args.save_baseline:
        BASELINE.write_text(json.dumps(current, ensure_ascii=False, indent=2) + "\n")
        print(f"baseline salvo: {BASELINE}")
        return 0
    return verdict(current, provider=args.provider, against=args.against)


def verdict(current: dict, *, provider: str, against: str | None = None) -> int:
    """The Spanish cases by the owner's limits, whatever the filter that chose them; the others by the baseline, which
    is OpenAI's and has no Spanish case."""
    spanish = {"cases": [case for case in current["cases"] if case["id"].startswith("plantao-es-")]}
    problems: list[str] = []
    if spanish["cases"] and not against:
        if undecided(spanish):
            sys.exit("Aceite não conferido: há rodadas perdidas por erro da API ou do juiz. Rode de novo.")
        problems = acceptance(spanish)
        partial = any(case["runs"] < 10 for case in spanish["cases"])
        print("aceite do espanhol: " + ("NÃO PASSOU" if problems else "parcial, com menos de 10 rodadas" if partial
                                        else "passou"), *problems, sep="\n  - ")
        if len(spanish["cases"]) == len(current["cases"]):
            return 1 if problems else 0
    if provider == "gemini" and not against:
        return 1 if problems else 0
    path = Path(against) if against else BASELINE
    if path.exists():
        worse = regressions(current, json.loads(path.read_text()))
        print(f"contra {path.name}: " + ("sem regressão" if not worse else "REGRESSÃO"), *worse, sep="\n  - ")
        problems += worse
    return 1 if problems else 0


async def _audit(args: argparse.Namespace) -> int:
    _keys()
    for mode in [args.mode] if args.mode else list(audit_mod.MODES):
        print(f"\n## {mode}\n")
        try:
            print(await audit_mod.audit(mode))
        except JudgeError as err:
            sys.exit(f"A auditoria falhou: {err}")
    print("tokens:", *USAGE.lines(), sep="\n")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m evals.flua")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="roda os casos e compara com o baseline")
    run.add_argument("--mode", choices=["lesson", "guided_lesson", "free_practice", "plantao"])
    run.add_argument("--language", choices=["en", "es"], help="só os casos do curso deste idioma")
    run.add_argument("--group", choices=list(SPANISH_GROUPS),
                     help="só os casos em espanhol de sofrimento (care) ou os que mudaram desde a última rodada paga (changed)")
    run.add_argument("--estimate", action="store_true", help="mostra quantas falas e quanto custa, sem rodar nada")
    run.add_argument("--max-usd", type=float,
                     help="não começa fala nova depois deste gasto, contado pelo preço mais alto; as já abertas terminam")
    run.add_argument("--provider", choices=["openai", "gemini"], default="openai",
                     help="a voz que responde; o Gemini, a primeira do Plantão, só roda o Plantão")
    run.add_argument("--case", action="append", help="id do caso (repetível)")
    # The baseline's run count by default: results only compare at the same count.
    run.add_argument("--runs", type=int, default=json.loads(BASELINE.read_text())["runs"] if BASELINE.exists() else 5)
    run.add_argument("--concurrency", type=int, default=4)
    run.add_argument("--save-baseline", action="store_true", help="grava este resultado como baseline")
    run.add_argument("--against", help="compara com este resultado em vez do baseline.json (ex.: o prompt "
                                       "antigo rodado na mesma sessão)")
    audit = sub.add_parser("audit", help="lista conflitos no prompt montado de cada modo")
    audit.add_argument("--mode", choices=list(audit_mod.MODES))
    args = parser.parse_args()
    return asyncio.run(_run(args) if args.command == "run" else _audit(args))


if __name__ == "__main__":
    sys.exit(main())
