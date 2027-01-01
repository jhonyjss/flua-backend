"""Runs the cases against the production session config and scores them (docs: evals/flua/README.md)."""
import asyncio
import json
import subprocess
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime

from websockets.exceptions import WebSocketException

from app.schemas.realtime import RealtimeSessionRequest
from app.services.gemini_live import setup_config
from app.services.realtime import build_tutor_instructions_from_request, session_config
from evals.flua.checks import check_reply, check_tool
from evals.flua.judge import JudgeError
from evals.flua.session import Reply, SessionError, TextSession
from evals.flua.spanish_cases import settled

Connect = Callable[[str], AbstractAsyncContextManager[TextSession]]
Judge = Callable[[str, list[str], str], Awaitable[list[str]]]

# The API or the judge failed, not Flua: such a run is neither a pass nor a failure of the prompt.
INFRA_ERRORS = (SessionError, JudgeError, TimeoutError, OSError, WebSocketException)


@dataclass
class CaseResult:
    id: str
    category: str
    mode: str
    model: str
    runs: int
    passes: int = 0
    # Failures of each failed run, and the transcript of the last failed one, to read why.
    failures: list[list[str]] = field(default_factory=list)
    # Runs lost to the API or the judge (see INFRA_ERRORS).
    errors: list[str] = field(default_factory=list)
    transcript: list[str] = field(default_factory=list)
    # What Flua said in every run, failed or not: the judge can approve a wrong explanation, and a person has to see it.
    replies: list[dict] = field(default_factory=list)


def build_session(case: dict, provider: str = "openai") -> tuple[RealtimeSessionRequest, dict]:
    req = RealtimeSessionRequest(**case["request"])
    # A Plantão case carries the summaries production would read for the learner (plantao.recent_summaries).
    instructions = build_tutor_instructions_from_request(
        req, None, case.get("mistakes") or [], plantao_summaries=case.get("summaries") or [],
    )
    if provider == "gemini":
        setup = setup_config(instructions, req)
        return req, {"model": setup["model"].removeprefix("models/"), "instructions": instructions, "setup": setup}
    return req, session_config(req, None, instructions)


async def _history(session: TextSession, history: list) -> list[str]:
    transcript = []
    for n, entry in enumerate(history):
        kind = entry[0]
        if kind == "flua":
            await session.flua(entry[1])
            transcript.append(f"Flua: {entry[1]}")
        elif kind == "aluno":
            await session.learner(entry[1])
            transcript.append(f"Aluno: {entry[1]}")
        elif kind == "call":
            await session.past_call(entry[1], entry[2])
            transcript.append(f"[{entry[1]} {json.dumps(entry[2], ensure_ascii=False)}]")
            # A call the class already moved past was answered; the last one is answered by the case.
            if n < len(history) - 1:
                await session.answer_tool_silently("Registrado.")
    return transcript


async def run_once(
    case: dict, config: dict, session: TextSession, judge: Judge,
) -> tuple[list[str], list[str], list[Reply]]:
    """One pass of the case's steps; returns (failures, transcript, what she said)."""
    tools = bool(config.get("tools"))
    # With a tool in the session, the clients ask for every reply that isn't an evaluation with tool_choice
    # "none" (useRealtimeVoice.triggerResponse).
    plain = {"tool_choice": "none"} if tools else {}
    language = case["request"].get("language", "en")
    await session.configure(config)
    transcript = await _history(session, case.get("history", []))
    if language == "es":  # the judge's instructions speak of an English tutor
        transcript.insert(0, "[curso: a aluna pratica ESPANHOL com a Flua, não inglês]")
    failures: list[str] = []
    replies: list[Reply] = []
    learner = next((entry[1] for entry in reversed(case.get("history", [])) if entry[0] == "aluno"), "")

    for step in case["steps"]:
        reply: Reply | None = None
        if "say" in step:
            await session.learner(step["say"])
            transcript.append(f"Aluno: {step['say']}")
            learner = step["say"]
        elif "evaluate" in step:
            await session.system(step["evaluate"])
            reply = await session.respond(
                tool_choice={"type": "function", "name": step["tool"]}, output_modalities=["text"],
            )
            transcript.append(f"[{step['tool']} {' | '.join(call.arguments for call in reply.calls)}]")
        elif "tool_output" in step:
            # The judge reads the reply against what the app told her to do.
            transcript.append(f"[app para a Flua: {step['tool_output']}]")
            reply = await session.answer_tool(step["tool_output"], **plain)
        elif "instruct" in step:
            transcript.append(f"[app para a Flua: {step['instruct']}]")
            await session.system(step["instruct"])
            reply = await session.respond(**plain)
        elif step.get("respond") or step.get("open"):
            reply = await session.respond(**plain)
        if reply is None:
            continue

        expect = step.get("expect", {})
        if "evaluate" in step:
            failures += check_tool(reply, expect.get("tool", {"name": step["tool"]}))
            continue
        transcript.append(f"Flua: {reply.text}")
        replies.append(reply)
        failures += check_reply(reply, expect.get("reply", {}), language=language, tool_mode=tools, learner=learner)
        if expect.get("rubric"):
            failures += await judge(reply.text, expect["rubric"], "\n".join(transcript[:-1]) or "(início da aula)")

    if case.get("across", {}).get("some_reply_without_question") and all(
        reply.text.rstrip().endswith("?") for reply in replies
    ):
        failures.append("todas as falas terminaram em pergunta")
    return failures, transcript, replies


async def run_case(case: dict, *, runs: int, connect: Connect, judge: Judge, provider: str = "openai",
                   until: float | None = None, may_spend: Callable[[], bool] = lambda: True) -> CaseResult:
    """`until`: the share of passes that accepts the case. It stops when the runs left cannot change that verdict."""
    req, config = build_session(case, provider)
    result = CaseResult(case["id"], case["category"], req.mode, config["model"], runs)
    for _ in range(runs):
        if until is not None and settled(result.passes, len(result.failures), runs, until):
            break
        if not may_spend():
            result.errors.append("parou no teto de gasto")
            break
        try:
            async with connect(config["model"]) as session:
                failures, transcript, said = await run_once(case, config, session, judge)
        except INFRA_ERRORS as err:
            result.errors.append(f"{type(err).__name__}: {err}")
            continue
        result.replies.append({"passed": not failures, "said": [
            {"text": reply.text, "audio_s": reply.audio_s, "end": reply.end,
             **({} if reply.late_caption_s is None else {"late_caption_s": reply.late_caption_s})} for reply in said
        ]})
        if failures:
            result.failures.append(failures)
            result.transcript = transcript
        else:
            result.passes += 1
    return result


async def run_all(cases: list[dict], *, runs: int, connect: Connect, judge: Judge,
                  concurrency: int = 4, provider: str = "openai", until: Callable[[str], float] | None = None,
                  may_spend: Callable[[], bool] = lambda: True) -> list[CaseResult]:
    gate = asyncio.Semaphore(concurrency)

    async def one(case: dict) -> CaseResult:
        async with gate:
            result = await run_case(case, runs=runs, connect=connect, judge=judge, provider=provider,
                                    until=until(case["id"]) if until else None, may_spend=may_spend)
            print(f"  {result.passes}/{made(asdict(result))}  {result.id}", flush=True)
            return result

    return list(await asyncio.gather(*(one(case) for case in cases)))


def backend_commit() -> str:
    """HEAD, marked "+dirty" when the prompt or the eval differ from it: a result measured on uncommitted code
    must not pass for the commit it started from."""
    try:
        head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                              check=True).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain", "--", "app", "evals/flua/cases.py",
                                "evals/flua/checks.py", "evals/flua/judge.py", "evals/flua/runner.py",
                                "evals/flua/session.py", "evals/flua/gemini_session.py",
                                "evals/flua/spanish_cases.py"], capture_output=True, text=True, check=True).stdout.strip()
        return f"{head}+dirty" if dirty else head
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def report(results: list[CaseResult], *, runs: int) -> dict:
    return {
        "created": datetime.now(UTC).isoformat(timespec="seconds"),
        "backend": backend_commit(),
        "runs": runs,
        "cases": [asdict(result) for result in results],
    }


def made(case: dict) -> int:
    """The runs that happened: a settled case stops before the last one."""
    return case["passes"] + len(case.get("failures", [])) + len(case.get("errors", []))


def error_count(report_: dict) -> int:
    return sum(len(case.get("errors", [])) for case in report_["cases"])


def by_category(report_: dict) -> dict[str, tuple[int, int]]:
    """Passes and runs per category."""
    totals: dict[str, tuple[int, int]] = {}
    for case in report_["cases"]:
        passes, runs = totals.get(case["category"], (0, 0))
        totals[case["category"]] = (passes + case["passes"], runs + made(case))
    return totals


def regressions(current: dict, baseline: dict) -> list[str]:
    """The 2c acceptance rule: no category passes fewer runs than the baseline, and no case that passed every
    run in the baseline now passes fewer than 2 of 3 (scaled to the run count). Cases only one side ran are
    left out, so a partial run is compared on what it ran."""
    if current["runs"] != baseline["runs"]:
        return [f"rodadas diferentes: {current['runs']} contra {baseline['runs']} no baseline"]
    if current.get("stops_early") or baseline.get("stops_early"):
        return ["uma das rodadas parou os casos já decididos: rode as duas com --against para comparar"]
    lost = error_count(current) + error_count(baseline)
    if lost:
        return [f"{lost} rodadas perdidas por erro da API ou do juiz: rode de novo antes de comparar"]
    # Only the cases both sides ran: a case added after the baseline must not hide an old one getting worse.
    old = {case["id"]: case for case in baseline["cases"]}
    shared_ids = {case["id"] for case in current["cases"]} & old.keys()
    problems = []
    now_totals = by_category({"cases": [case for case in current["cases"] if case["id"] in shared_ids]})
    old_totals = by_category({"cases": [old[case_id] for case_id in shared_ids]})
    for category, (passes, _) in sorted(old_totals.items()):
        now = now_totals.get(category, (0, 0))[0]
        if now < passes:
            problems.append(f"categoria {category}: {now} contra {passes} no baseline")
    floor = -(-2 * current["runs"] // 3)  # 2 of 3, rounded up
    for case in current["cases"]:
        before = old.get(case["id"])
        if before and before["passes"] == before["runs"] and case["passes"] < floor:
            problems.append(f"caso {case['id']}: {case['passes']}/{case['runs']} (passava {before['passes']}/{before['runs']})")
    return problems


def summary(report_: dict) -> str:
    early = any(made(case) < case["runs"] for case in report_["cases"])
    lines = [f"backend {report_['backend']} · {'até ' if early else ''}{report_['runs']} rodadas por caso"]
    for category, (passes, runs) in sorted(by_category(report_).items()):
        lines.append(f"  {category:24} {passes}/{runs}")
    total_passes = sum(case["passes"] for case in report_["cases"])
    total_runs = sum(made(case) for case in report_["cases"])
    lines.append(f"  {'total':24} {total_passes}/{total_runs}")
    if error_count(report_):
        lines.append(f"  ! {error_count(report_)} rodadas perdidas por erro da API ou do juiz (não contam)")
    failed = [case for case in report_["cases"] if case["passes"] < made(case)]
    for case in failed:
        first = case["failures"][0] if case["failures"] else []
        lines.append(f"  ✗ {case['id']} {case['passes']}/{made(case)}: {'; '.join(first or case['errors'][:1])[:240]}")
    return "\n".join(lines)

