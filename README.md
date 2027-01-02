# FlueAI Backend (FastAPI)

Backend separado do FlueAI — concentra **todas as integrações de IA** e o **billing**, extraídos do servidor Nitro do app Nuxt. O frontend autentica via Supabase e envia o access token como `Authorization: Bearer`; os paths `/api/ai/*`, `/api/voice/*`, `/api/avatar/*` e `/api/realtime/*` são idênticos ao contrato antigo do Nuxt.

## Stack

Python 3.12 · FastAPI · httpx · PyJWT · Stripe SDK · pytest. Provedores via REST (Anthropic, OpenAI, Replicate, Google TTS, ElevenLabs, Deepgram).

## Rodando

```bash
cp .env.example .env
docker compose up --build   # http://localhost:8000 (docs em /docs)

# ou local:
pip install -r requirements-dev.txt
uvicorn app.main:app --reload --port 8000
pytest
```

No Nuxt, `NUXT_PUBLIC_API_BASE=http://localhost:8000` (default em `nuxt.config.ts`). Os services em `app/services/aiService.ts`, `avatarService.ts`, `voiceService.ts` e `realtimeService.ts` chamam este backend via `apiFetch`.

## Endpoints — paridade 100% com o Nuxt (rotas Nitro removidas)

| Endpoint | Status |
|---|---|
| `GET /health` | ✅ |
| **Painel** | |
| `DELETE /api/admin/users/{id}` | ✅ (só admin; a mesma exclusão de `DELETE /api/users/me`, com uma linha em `panel_actions` escrita antes, migração `20261222000200` do `flueai`) |
| **AI** | |
| `POST /api/ai/grammar-analysis` | ✅ |
| `POST /api/ai/conversation-response` | ✅ (cenários, lessonContext, teacherMode) |
| `POST /api/ai/help-answer` | ✅ |
| `POST /api/ai/learning-recommendations` | ✅ |
| `POST /api/ai/validate-objective` | ✅ |
| `POST /api/ai/generate-suggestions` | ✅ |
| `POST /api/ai/dynamic-examples` | ✅ |
| `POST /api/ai/assist` | ✅ (qualquer conta logada: até 10 por minuto, 5 em cada uma das 2 máquinas, porque o limite fica na memória de cada máquina; texto até 4.000 caracteres, sem teto para admin; o guia dos rooms usa) |
| `POST /api/ai/generate-class` | ✅ (só admin) |
| `POST /api/ai/generate-room` | ✅ (só admin) |
| `POST /api/ai/generate-image` | ✅ (Replicate + Supabase Storage; só admin) |
| `POST /api/ai/transcribe` | ✅ JSON base64 PCM (até 2 MB) + multipart (até 500 KB); 400 por dia e 1 hora de áudio, somada com `score-repeat` |
| `POST /api/ai/speech-correct` | ✅ pipeline ASR local (só admin); nunca uma URL |
| `POST /api/ai/score-repeat` | ✅ fala das Rotas (Deepgram + WER; até 500 KB; 500 por dia; guarda transcrição e nota em `route_speech_scores`) |
| **Voice** | |
| `POST /api/voice/chat` | ✅ OpenAI Responses + tutor prompt; modelo e tamanho da resposta são do servidor; 200 por dia |
| `GET/POST /api/voice/usage` | ✅ Supabase `voice_usage` |
| **Avatar** | |
| `POST /api/avatar/speak` | ✅ até 5.000 caracteres por pedido e 20.000 por dia, com `tts-whisper`; ElevenLabs e Deepgram só para admin |
| `POST /api/avatar/tts-whisper` | ✅ TTS + Whisper timestamps |
| `GET /api/avatar/model` | ✅ proxy GLB Ready Player Me |
| **Realtime** | |
| `POST /api/realtime/session` | ✅ (devolve `promptVersion`: etiqueta de `FLY_IMAGE_REF` ou `dev`; `provider` `openai` ou `gemini` — Gemini Live só na aula guiada e no Plantão, quando o app manda `voiceProviders` com `gemini` e há `GEMINI_API_KEY`: na aula guiada, para contas em `GEMINI_LIVE_USER_IDS`; no Plantão, para essas contas ou para todas com `GEMINI_PLANTAO_ALL=true` (padrão `false`). Se o Google não der o token, o Plantão responde `openai`, grava o motivo em `plantao_sessions.fallback_reason` (`quota`, `denied`, `timeout`, `upstream`; `client` quando o app manda `plantao.openaiOnly`) e o log diz `plantao_reserve_used reason=<motivo>`; a aula guiada responde 502/504. Velocidade da voz na OpenAI: `OPENAI_REALTIME_GUIDED_VOICE_SPEED` (aula guiada, padrão 1.1) e `OPENAI_REALTIME_PLANTAO_VOICE_SPEED` (Plantão, padrão 1.0). Segurança (spec do app 2026-12-11-seguranca-voz-e-contas): o Plantão grátis reserva e gasta os minutos grátis ao abrir (`plantao_free_reservations`, migração `20261211_free_plantao_reservations` do `flueai`) e a Retomada não reserva de novo; cada reserva entrega até 10 credenciais de voz, a da abertura incluída (`take_plantao_free_credential`, migração `20261225000100_plantao_free_credentials` do `flueai`), e depois responde 403 `plantao_free_minutes_exhausted`; na OpenAI, cuja credencial não é de uso único, a do Plantão grátis abre sessões por até 60 s; o token do Gemini vence 30 s depois do saldo da sessão (30 min para admin); no modo `lesson`, conta sem assinatura só abre as aulas grátis do site (`lessonId` em `app/services/site_lessons.py`) enquanto há tempo da aula e se a pessoa não a fez em outra conta (403 `lesson_for_subscribers`, `lesson_time_expired`, `lesson_free_used` ou `lesson_unavailable`; migração `20261211_site_free_lessons_by_person`); aula guiada e Plantão usam sempre o modelo mini; os Minutos grátis do Plantão e as aulas de teste são da pessoa, pelo HMAC do e-mail normalizado com `PERK_IDENTITY_SECRET` (`free_perks_by_person`, migração `20261211_free_registry_by_person`; sem o segredo, o grátis falha fechado; as contas em `PERK_EXEMPT_USER_IDS` são cada uma a sua própria pessoa; backfill único: `python -m app.services.free_perks backfill`)) |
| `POST /api/realtime/session-metrics` | ✅ contadores de uma sessão de voz → `voice_session_metrics` |
| **Plantão com a Flua** (só no app) | |
| `GET /api/plantao/context` · `POST /api/plantao/heartbeat` · `POST /api/plantao/summaries` | ✅ (a sessão é `POST /api/realtime/session` com `mode: "plantao"`; assunto recusado pela moderação: 422 `topic_refused`, ou 422 `topic_needs_care`, com o CVV, quando a categoria é de autolesão) |
| `POST /api/reports` | ✅ "Denunciar resposta" no app → `flua_reports` (migração `20261212_plantao_fallback_and_reports` do `flueai`): `{ screen: "aula"|"plantao", sessionId?, detail? (≤120), fluaLines (≤5, cada ≤400), reason: "offensive"|"wrong"|"inappropriate"|"other", note? (≤1000) }` → 201 `{ id }`; 401 sem conta; 422 fora do contrato; 429 `report_limit` na 11ª da hora da conta (contada na tabela); 503 `report_unavailable` |
| **Stories** (leitura graduada) | |
| `GET /api/stories` · `POST /api/stories/{id}/open` · `/progress` · `/complete` | ✅ (cota semanal, XP e ofensiva pelo núcleo) |
| **Billing / users / content** | ✅ (inalterados) |

## Batalha da Comunicação

Antes de usar os endpoints autenticados, aplicar a migração `supabase/migrations/20261216_communication_battles.sql` do repositório `flueai`. O backend usa o cliente administrativo existente. A função `public.communication_battle` requer `service_role`. Nenhuma chave adicional é necessária.

- `GET /api/battles` retorna a partida ativa ou mais recente, a posição mensal e quantas das três partidas diárias restam. A leitura não registra o aluno na temporada.
- `POST /api/battles/find` retoma, pareia ou cria a partida. `POST /api/battles/join` recebe `{"invite":"…"}` e disputa a mesma vaga. O link compartilhado usa `/api/battles/invite#<código>` e só abre o app.
- `GET /api/battles/{id}` e `POST /api/battles/{id}/answer` retornam apenas a questão atual e as correções liberadas. O envio usa `{"round":1,"choice":0}`, com rodadas de 1 a 6 e opções de 0 a 2. A primeira escolha confirmada prevalece.
- `GET /api/battles/ranking` retorna os 50 primeiros e o próprio aluno, quando classificado. O nível de `learning_profiles` fica fixo a partir da primeira participação do mês. A ausência desse perfil usa A1 no piloto. A faixa é autodeclarada.
- A partida dura 24 horas. A pontuação pertence ao mês de abertura e o limite diário conta partidas concluídas no dia de São Paulo. Partidas vencidas pelo prazo não consomem cota. Os pontos não alteram XP nem a cobrança.

### Perguntas inéditas por aluno

O [catálogo](app/services/battle_catalog.py) combina as 60 perguntas iniciais com 1.800 variações de gramática e 1.800 de vocabulário. Cada faixa A1–C2 tem 305 de cada categoria, suficientes para 101 partidas de seis perguntas por aluno. Para expandir o conteúdo, adicione conjuntos compatíveis em `app/data/battle_*.json` e valide o conjunto inteiro com [test_battle_catalog.py](tests/test_battle_catalog.py).

Cada participante reserva seis frases ao criar ou aceitar a partida, inclusive as que não chegou a responder. O histórico atravessa meses, níveis, adversários e versões do catálogo. Expirar uma partida ou excluir a conta do adversário não libera as frases. Excluir a própria conta remove as reservas daquele aluno.

A identidade é o SHA-256 da frase inglesa normalizada em NFKC. O cálculo usa letras ASCII minúsculas e dígitos, converte cada sequência de outros caracteres em um espaço e remove espaços nas bordas. Trocar a instrução em português, mudar a ordem das opções ou rever a explicação mantém a identidade da frase. Paráfrases diferentes podem compartilhar o mesmo objetivo pedagógico.

A ação interna `history` da RPC informa ao backend o nível e as chaves reservadas. Não há rota pública de histórico. O backend sorteia três itens de gramática e três de vocabulário, com preferência por explicações e palavras-alvo variadas. O banco confere as chaves novamente sob trava antes de ocupar a vaga. Reabrir a mesma batalha recupera as mesmas questões.

| Caso | Comportamento |
|---|---|
| Busca automática | Pular partidas com qualquer frase reservada pelo aluno. |
| Link com sobreposição | HTTP 409 com `detail.code = battle_repeat`. A vaga continua livre. |
| Nenhuma combinação inédita de 3 + 3 | HTTP 409 com `detail.code = battle_exhausted`. Não criar partida, repetir perguntas ou consumir cota. Ampliar o catálogo com frases novas. |

Para verificar localmente, rodar `python -m pytest tests/test_battles.py tests/test_battle_invite.py tests/test_battle_catalog.py`. No projeto `flueai`, testar `supabase/tests/communication_battles.test.sql` em banco local descartável com a fila vazia. Após migrar o Supabase local completo, regenerar os tipos do projeto com `supabase gen types typescript --local`, conferir o resultado e só então atualizar `app/types/database.types.ts`.

## Arquitetura

```
app/
  core/       config · auth · rate_limit · http
  schemas/    ai · voice · avatar · speech · …
  services/
    ai/       conversation · grammar · validate_objective · … (prompts modulares)
    voice/    chat · usage
    avatar/   tts_whisper · model_proxy
    openai_client · replicate_client · anthropic_client · stt · tts · realtime
  routers/    ai · voice · avatar · realtime · billing · health · …
tests/        pytest com MockTransport — sem chamadas de rede reais
```

Limites por dia das rotas de IA: por conta e por máquina, na memória (`app/core/rate_limit.py`). São 2 máquinas, então o máximo real é o dobro, e um deploy zera a conta. As rotas de texto de aluno em `/api/ai/*` somam 300 por dia, com até 24.000 caracteres por pedido.

Prompts do tutor: fonte única em `app/services/tutor_instructions.py` (usado por `/api/realtime/session` e `/api/voice/chat`).

Memória do Plantão: a sessão lê os 30 resumos mais novos da conta (`plantao.MEMORY_WINDOW`), e o prompt põe primeiro os
do mesmo assunto (sem diferença de maiúsculas, acentos e espaços), no máximo 5 em 1.500 caracteres. Um Plantão sobre um
assunto mais velho que os últimos 30 resumos não é achado. Rastreio de cada Plantão: tabela `plantao_sessions`, com as
consultas do dono em `docs/plantao-rastreio.md`.

## Git

Repositório independente em `flueai-ai-backend/`; pode ser versionado à parte do monorepo Nuxt.
