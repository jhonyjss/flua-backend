# Rastreio dos Plantões: consultas prontas

Spec: `flueai-app` `docs/specs/2026-12-11-plantao-memoria-rastreio-limites.md`, ticket B1 (histórias 5 e 6).

## O que existe

A tabela `public.plantao_sessions` (migração `flueai` `supabase/migrations/20261211_plantao_sessions.sql`) tem uma linha
por Plantão:

| Coluna | O que é |
|---|---|
| `user_id`, `session_id` | a conta e o Plantão (o `sessionId` que o app cria) |
| `started_at` | quando a primeira sessão de voz do Plantão abriu |
| `provider`, `model` | o provedor e o modelo da **última** sessão do Plantão (`openai` ou `gemini`) |
| `language`, `level`, `topic` | o formulário: idioma da conversa (`en`, `pt`), nível e assunto |
| `seconds_used` | os segundos do Plantão, das batidas (o mesmo total de `lesson_time_usage`) |
| `last_heartbeat_at` | a última batida com segundos; vazio = o Plantão abriu e nenhuma batida com segundos chegou |
| `fallback_reason` | por que a **última** sessão abriu na OpenAI e não no Gemini (migração `20261212_plantao_fallback_and_reports.sql`); vazio = não foi reserva |

Como a linha muda:

- Nasce quando `POST /api/realtime/session` abre o Plantão. Uma recusa (minutos, assunto, moderação fora do ar) ou uma
  sessão de voz que falha não deixa linha.
- Uma Retomada ou a reserva na OpenAI abre outra sessão com o mesmo `sessionId`: muda `provider` e `model`, e o início e
  os segundos ficam. Um Plantão que começou no Gemini e caiu na reserva aparece como `openai`.
- O motivo da reserva (ADR 0005 do `flueai-app`): `quota` (o Google respondeu 429 ou `RESOURCE_EXHAUSTED`: crédito ou
  cota acabou), `denied` (401 ou 403, ou 400 com `API_KEY_INVALID`/`API_KEY_EXPIRED`: chave suspensa, inválida ou vencida,
  cobrança desligada), `timeout` (o Google não respondeu em 5 s, ou a
  rede falhou), `upstream` (outro erro do Google) e `client` (o app pediu a reserva: a sessão do Gemini não conectou, e a conta estaria no Gemini;
  só os apps com o ticket 04 mandam `openaiOnly`, e os anteriores deixam o campo vazio). Uma Retomada que volta ao
  Gemini limpa o campo. O log de cada reserva diz `plantao_reserve_used reason=<motivo> google_status=<status>`, com o status que o
  Google respondeu (`-` quando ele não respondeu).
- Cada batida com segundos (`POST /api/plantao/heartbeat`) grava `seconds_used` e `last_heartbeat_at`. A leitura de 0 s
  que o app faz antes de abrir a voz não conta como batida.
- A linha some com a conta.
- O rastreio nunca bloqueia o aluno: se a escrita falhar ou passar de 2 s, o log diz `plantao: session not traced` ou
  `plantao: beat not traced`, e o Plantão segue.

Os dados começam no deploy do backend com o B1. Para os Plantões de antes, veja a última consulta.

## Como usar

Rode no SQL Editor do Supabase (só leitura). Troque as datas do bloco `periodo`. As datas são do horário de São Paulo.

Para tirar as suas contas de teste, acrescente ao `where` o filtro que você já usa (ele não fica no repo). Para tirar as
contas admin:

```sql
and not exists (select 1 from public.profiles p where p.id = s.user_id and p.role = 'admin')
```

## 1. Cada Plantão do período

Quem, quando, provedor e modelo, idioma, nível, assunto e minutos.

```sql
with periodo as (
  select timestamp '2026-12-01' at time zone 'America/Sao_Paulo' as de,
         timestamp '2027-01-01' at time zone 'America/Sao_Paulo' as ate
)
select
  s.started_at at time zone 'America/Sao_Paulo' as inicio,
  u.email,
  s.user_id,
  s.provider,
  s.model,
  s.language as idioma,
  s.level as nivel,
  s.topic as assunto,
  round(s.seconds_used / 60.0, 1) as minutos,
  s.last_heartbeat_at at time zone 'America/Sao_Paulo' as ultima_batida
from periodo, public.plantao_sessions s
join auth.users u on u.id = s.user_id
where s.started_at >= periodo.de and s.started_at < periodo.ate
order by s.started_at desc;
```

## 2. Quem abriu Plantões, e quantos minutos usou

Uma linha por aluno no período.

```sql
with periodo as (
  select timestamp '2026-12-01' at time zone 'America/Sao_Paulo' as de,
         timestamp '2027-01-01' at time zone 'America/Sao_Paulo' as ate
)
select
  u.email,
  s.user_id,
  count(*) as plantoes,
  round(sum(s.seconds_used) / 60.0, 1) as minutos,
  count(*) filter (where s.seconds_used = 0) as sem_conversa,
  min(s.started_at) at time zone 'America/Sao_Paulo' as primeiro,
  max(s.started_at) at time zone 'America/Sao_Paulo' as ultimo
from periodo, public.plantao_sessions s
join auth.users u on u.id = s.user_id
where s.started_at >= periodo.de and s.started_at < periodo.ate
group by u.email, s.user_id
order by minutos desc;
```

## 3. Totais do período, por provedor

```sql
with periodo as (
  select timestamp '2026-12-01' at time zone 'America/Sao_Paulo' as de,
         timestamp '2027-01-01' at time zone 'America/Sao_Paulo' as ate
)
select
  coalesce(s.provider, 'total') as provedor,
  count(distinct s.user_id) as alunos,
  count(*) as plantoes,
  round(sum(s.seconds_used) / 60.0, 1) as minutos,
  round(avg(s.seconds_used) / 60.0, 1) as minutos_por_plantao
from periodo, public.plantao_sessions s
where s.started_at >= periodo.de and s.started_at < periodo.ate
group by rollup (s.provider)
order by s.provider nulls last;
```

## 4. Por dia

```sql
with periodo as (
  select timestamp '2026-12-01' at time zone 'America/Sao_Paulo' as de,
         timestamp '2027-01-01' at time zone 'America/Sao_Paulo' as ate
)
select
  (s.started_at at time zone 'America/Sao_Paulo')::date as dia,
  count(distinct s.user_id) as alunos,
  count(*) as plantoes,
  round(sum(s.seconds_used) / 60.0, 1) as minutos
from periodo, public.plantao_sessions s
where s.started_at >= periodo.de and s.started_at < periodo.ate
group by 1
order by 1;
```

## 5. Assuntos mais pedidos

Sem diferença de maiúsculas e acentos, como a memória da Flua compara os assuntos. `exemplo` mostra uma das formas
digitadas.

```sql
with periodo as (
  select timestamp '2026-12-01' at time zone 'America/Sao_Paulo' as de,
         timestamp '2027-01-01' at time zone 'America/Sao_Paulo' as ate
)
select
  lower(translate(s.topic, 'ÁÀÂÃÄÉÈÊËÍÌÎÏÓÒÔÕÖÚÙÛÜÇáàâãäéèêëíìîïóòôõöúùûüç',
                           'AAAAAEEEEIIIIOOOOOUUUUCaaaaaeeeeiiiiooooouuuuc')) as assunto,
  min(s.topic) as exemplo,
  count(*) as plantoes,
  count(distinct s.user_id) as alunos,
  round(sum(s.seconds_used) / 60.0, 1) as minutos
from periodo, public.plantao_sessions s
where s.started_at >= periodo.de and s.started_at < periodo.ate
group by 1
order by plantoes desc, minutos desc
limit 30;
```

## 6. Plantões que abriram e não conversaram

Nenhuma batida com segundos chegou (`last_heartbeat_at` vazio) ou nenhum segundo contou. Ajuda a achar falha de
conexão por provedor.

```sql
with periodo as (
  select timestamp '2026-12-01' at time zone 'America/Sao_Paulo' as de,
         timestamp '2027-01-01' at time zone 'America/Sao_Paulo' as ate
)
select
  s.provider,
  s.model,
  count(*) filter (where s.last_heartbeat_at is null) as sem_batida,
  count(*) filter (where s.seconds_used = 0) as sem_segundos,
  count(*) as plantoes
from periodo, public.plantao_sessions s
where s.started_at >= periodo.de and s.started_at < periodo.ate
group by s.provider, s.model
order by plantoes desc;
```

## 7. Reservas na OpenAI, por motivo

Muitos `quota` ou `denied` num dia: o crédito do Google acabou ou a chave foi suspensa.

```sql
with periodo as (
  select timestamp '2026-12-01' at time zone 'America/Sao_Paulo' as de,
         timestamp '2027-01-01' at time zone 'America/Sao_Paulo' as ate
)
select
  (s.updated_at at time zone 'America/Sao_Paulo')::date as dia,
  s.fallback_reason as motivo,
  count(*) as plantoes,
  count(distinct s.user_id) as alunos
from periodo, public.plantao_sessions s
where s.fallback_reason is not null and s.updated_at >= periodo.de and s.updated_at < periodo.ate
group by 1, 2
order by 1 desc, plantoes desc;
```

`updated_at` muda a cada batida também: o dia é o da última atividade do Plantão, perto do dia da reserva.

## 8. Plantões de antes do rastreio

Antes do B1, o tempo de cada Plantão já ficava em `lesson_time_usage` (linha `plantao:<sessionId>`), e o assunto só
nos resumos (`plantao_summaries`, quando houve resumo). Sem provedor nem modelo.

```sql
select
  t.created_at at time zone 'America/Sao_Paulo' as primeira_batida,
  u.email,
  t.user_id,
  round(t.consumed_seconds / 60.0, 1) as minutos,
  r.topic as assunto,
  r.language as idioma,
  r.level as nivel
from public.lesson_time_usage t
join auth.users u on u.id = t.user_id
left join public.plantao_summaries r
  on r.user_id = t.user_id and r.session_id::text = substring(t.lesson_id from 9)
where t.lesson_id like 'plantao:%'
order by t.created_at desc;
```
