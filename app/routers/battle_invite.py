"""An app-opening page only. The fragment never reaches FastAPI or its access log."""
from fastapi import APIRouter
from fastapi.responses import HTMLResponse

router = APIRouter()


@router.get("/api/battles/invite", include_in_schema=False)
async def invite_landing() -> HTMLResponse:
    return HTMLResponse(_PAGE, headers={
        "Cache-Control": "no-store",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                                   "frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        "X-Robots-Tag": "noindex, nofollow",
    })


_PAGE = """<!doctype html>
<html lang="pt-BR">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>Convite para a Batalha da Comunicação • Flue.AI</title>
<style>
body{margin:0;background:#faf9ff;color:#17172a;font:17px/1.55 system-ui;min-height:100svh;display:grid;place-items:center}
main{max-width:23rem;margin:18px;padding:32px 24px;border:1px solid #e9e7f2;border-radius:24px;background:white;text-align:center}
b,a{color:#5946be}h1{font-size:29px;line-height:1.2}p{color:#56556c}
#open{display:block;background:linear-gradient(110deg,#0b80ac,#6b5ad8);color:white;border-radius:16px;
padding:15px 12px;margin:24px 0 16px;text-decoration:none;font-weight:700}
</style>
<main>
<b>Flue.AI</b><h1>Batalha da Comunicação</h1>
<p id="message">Para participar, abra o link completo que recebeu.</p>
<a id="open" href="flueai://batalha">Abrir o Flue.AI</a>
<a href="https://www.flueai.io/aplicativo">Baixar o aplicativo</a>
</main>
<script>
const code = location.hash.slice(1);
if (/^[a-f0-9]{32}$/.test(code)) {
  document.getElementById('open').href = 'flueai://batalha?convite=' + code;
  document.getElementById('message').textContent =
    'Você recebeu um desafio! Abra o app para aceitar e responder às seis perguntas da Flua no seu horário.';
}
</script>
</html>"""
