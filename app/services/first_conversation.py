"""One scoped, anonymous Gemini conversation. A ticket is neither an API key nor a user token."""
import asyncio
import hashlib
import hmac
import ipaddress
import json
import logging
import re
import secrets
from contextlib import suppress
from urllib.parse import quote
from uuid import uuid4

import websockets
from fastapi import HTTPException, Request, WebSocket

from app.core.auth import AuthUser
from app.core.config import get_settings
from app.core.rate_limit import check_rate_limit
from app.schemas.realtime import PlantaoSession, RealtimeSessionRequest
from app.services import free_perks, gemini_live, plantao_media, plantao_wallet
from app.services import supabase_admin as db
from app.services.realtime import build_tutor_instructions_from_request

logger = logging.getLogger(__name__)
SECONDS = 120
GOALS = {
    "interview": ("Entrevista de emprego", "intermediate", "Hi! Tell me a little about yourself."),
    "travel": ("Check-in no hotel", "basic", "Hi! How many nights are you staying?"),
    "conversation": ("Meu fim de semana", "basic", "What did you do last weekend?"),
    "beginner": ("Apresentação pessoal", "starting", "Hi, I’m Flua. What’s your name?"),
    "advanced": ("Reunião de projeto", "advanced", "How long have you been working on this project?"),
}
COMMANDS = {
    "translate": "Traduza a última pergunta para o português e repita a pergunta em inglês.",
    "hint": "Dê uma dica curta em português e o início de uma resposta em inglês. Espere o aluno.",
    "repeat": "Repita lentamente a última pergunta em inglês, sem explicações.",
}


def unavailable():
    return HTTPException(503, {"code": "first_conversation_unavailable"})


def _configured() -> bool:
    cfg = get_settings()
    return bool(cfg.first_conversation_enabled and cfg.perk_identity_secret and cfg.gemini_api_key
                and cfg.gemini_live_voice and cfg.gemini_live_model)


def _digest(purpose: str, value: str) -> str:
    secret = get_settings().perk_identity_secret
    if not secret:
        raise unavailable()
    return hmac.new(secret.encode(), f"first-conversation:v1:{purpose}:{value}".encode(), hashlib.sha256).hexdigest()


def _network(request: Request | WebSocket) -> str:
    # Production must only be reachable through Fly Proxy. Never rely on X-Forwarded-For.
    cfg = get_settings()
    if cfg.app_env == "production" or cfg.fly_image_ref:
        raw = request.headers.get("fly-client-ip")
    else:
        raw = request.client.host if request.client else None
    try:
        ip = ipaddress.ip_address(raw)
    except ValueError:
        raise unavailable() from None
    if ip.version == 6:
        ip = ip.ipv4_mapped or ipaddress.ip_network((ip, 64), strict=False).network_address
    return _digest("network", str(ip))


async def _call(name: str, **params) -> dict:
    try:
        async with asyncio.timeout(4):
            data = await db.rpc("first_conversation_" + name, params)
        if isinstance(data, dict) and isinstance(data.get("status"), str):
            return data
    except Exception as exc:  # noqa: BLE001 - never expose DB or transport errors
        logger.warning("First conversation %s unavailable (%s)", name, type(exc).__name__)
    raise unavailable()


async def issue(request: Request, installation: str, goal: str, consent: str) -> dict:
    if not _configured():
        raise unavailable()
    # By network first: one address must not use up the turn of everyone else.
    network = _network(request)
    if not check_rate_limit(f"first_issue:{network}", 10, 60) or not check_rate_limit("first_issue", 100, 60):
        raise HTTPException(429, {"code": "first_conversation_limited"})
    cfg = get_settings()
    session = str(uuid4())
    ticket, token = "fc1." + secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    data = await _call("issue", p_session=session, p_device=_digest("device", installation),
                       p_network=network, p_ticket=_digest("ticket", ticket),
                       p_claim=_digest("claim", token), p_goal=goal, p_consent=consent,
                       p_daily_cap=cfg.first_conversation_daily_cap)
    if data["status"] == "used":
        raise HTTPException(409, {"code": "first_conversation_used"})
    if data["status"] == "limited":
        raise HTTPException(429, {"code": "first_conversation_limited"})
    if data["status"] != "issued":
        raise unavailable()
    return {"sessionId": session, "clientSecret": ticket, "claimToken": token,
            "provider": "gemini", "model": cfg.gemini_live_model, "mediaRelay": True, "maxSeconds": SECONDS}


async def claim(user: AuthUser, session: str, token: str) -> dict:
    # A kill switch stops new calls, not a learner saving a session already completed.
    try:
        identity = free_perks.person_key(user.email, user.id)
    except free_perks.NoPersonKey:
        raise unavailable() from None
    launch = plantao_wallet._launch() if plantao_wallet.enabled() else None
    params = {
        "p_session": session, "p_claim": _digest("claim", token), "p_user_id": user.id, "p_email": user.email,
        "p_identity": identity, "p_launch_at": launch.isoformat() if launch else None,
        "p_model": get_settings().gemini_live_model,
    }
    for attempt in range(3):
        data = await _call("claim", **params)
        if data["status"] != "busy":
            break
        if attempt < 2:
            await asyncio.sleep(0.35)
    if data["status"] == "invalid":
        raise HTTPException(403, {"code": "first_conversation_invalid"})
    if data["status"] != "claimed" or data.get("goal") not in GOALS:
        raise unavailable()
    return {"claimed": True, "goal": data["goal"]}


def _commands(opening: str):
    sent = 0

    def translate(message: dict) -> dict:
        nonlocal sent
        content = message["clientContent"]
        cmd = content["turns"][0]["parts"][0]["text"]
        # plantao_media validates the exact shape and size before this callback.
        if content["turnComplete"] is not True or sent >= 12:
            raise ValueError
        if cmd == "start" and sent == 0:
            instruction = f"Faça apenas esta pergunta em inglês e escute a resposta: {opening}"
        elif cmd in COMMANDS and sent:
            instruction = COMMANDS[cmd]
        else:
            raise ValueError
        sent += 1
        return {"clientContent": {"turns": [{"role": "user", "parts": [{"text": instruction}]}], "turnComplete": True}}

    return translate


async def _bridge(ws: WebSocket, upstream, ticket_hash: str, opening: str):
    model = get_settings().gemini_live_model.removeprefix("models/")
    await upstream.send(json.dumps({"setup": {"model": "models/" + model}}))
    ready = json.loads(await asyncio.wait_for(upstream.recv(), 8))
    if "setupComplete" not in ready:
        raise ValueError
    deadline = asyncio.get_running_loop().time() + SECONDS
    active = await _call("media", p_action="start", p_ticket=ticket_hash)
    if active["status"] != "live":
        raise ValueError
    # A timeout here is the expected end of a completed trial.
    with suppress(TimeoutError):
        async with asyncio.timeout_at(deadline):
            await ws.send_json({"setupComplete": {}})
            tasks = [
                asyncio.create_task(plantao_media._to_google(ws, upstream, guest_command=_commands(opening))),
                asyncio.create_task(plantao_media._to_device(ws, upstream)),
            ]
            try:
                finished, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in finished:
                    task.result()
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)


async def relay(ws: WebSocket):
    await ws.accept()
    code, connected = 1008, False
    try:
        if not _configured() or not check_rate_limit(f"first_live:{_network(ws)}", 10, 60):
            return
        async with asyncio.timeout(10):
            hello = await plantao_media._read(ws, 256)
            value = hello.get("ticket")
            if len(hello) != 1 or not isinstance(value, str) or not re.fullmatch(r"fc1\.[A-Za-z0-9_-]{43}", value):
                return
            # Counted only for a well-formed ticket: garbage must not close the door to a real one.
            if not check_rate_limit("first_live", 100, 60):
                return
            ticket_hash = _digest("ticket", value)
            setup = await plantao_media._read(ws, 2048)
            # As for paid sessions, ignore the client's setup completely.
            if not isinstance(setup.get("setup"), dict):
                return
            data = await _call("media", p_action="connect", p_ticket=ticket_hash)
            if data["status"] != "connected":
                return
            connected = True
        code = 1011
        topic, level, question = GOALS[data["goal"]]
        form = PlantaoSession(sessionId=data["sessionId"], topic=topic, language="en", level=level,
                              correctionMode="teacher")
        req = RealtimeSessionRequest(mode="plantao", plantao=form)
        instructions = build_tutor_instructions_from_request(req) + (
            "\n# Primeira conversa, até dois minutos\n"
            f"Abra somente com a pergunta: {question} "
            "Não faça apresentação ou cadastro. Espere o aluno. Use respostas curtas. "
            "Se precisar corrigir, ajuste só um ponto, explique em português e convide o aluno a tentar de novo. "
            "Pratique somente este cenário. Não peça dados pessoais. Use nomes fictícios."
        )
        result = await gemini_live.first_conversation(req, instructions, SECONDS)
        url = plantao_media.GEMINI + "?access_token=" + quote(result["clientSecret"], safe="")
        async with websockets.connect(url, open_timeout=8, close_timeout=1, max_size=2**20) as upstream:
            await _bridge(ws, upstream, ticket_hash, question)
            code = 1000
    except Exception as exc:  # noqa: BLE001 - never log a URL, message, transcript or credential.
        logger.info("First conversation socket stopped (%s)", type(exc).__name__)
    finally:
        if connected:
            with suppress(HTTPException):
                await _call("media", p_action="end", p_ticket=ticket_hash)
        with suppress(Exception):
            await ws.close(code=code)
