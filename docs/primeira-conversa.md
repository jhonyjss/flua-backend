# Primeira conversa de inglês antes do cadastro

A API abre um Plantão curto com a voz configurada em `GEMINI_LIVE_VOICE` e o modelo de `GEMINI_LIVE_MODEL`. O cliente não recebe credenciais do provedor. O servidor usa um cenário fixo e não lê histórico de conta. O recurso vem desligado. Desligá-lo impede novas entradas e mantém a vinculação de conversas já realizadas.

## Ativação

1. Conferir a política de privacidade, o consentimento de voz e o orçamento. Testar em ambiente isolado. Aplicar a migração `20261221000100_first_conversation.sql` no repositório do site após as migrações da carteira e do idioma do Plantão. Atualizar os tipos Supabase da instância de desenvolvimento completa. Os papéis do aplicativo não têm acesso às novas tabelas ou funções.
2. Implantar a API com `FIRST_CONVERSATION_ENABLED=false`. Configurar o acesso Supabase habitual, `PERK_IDENTITY_SECRET`, Gemini Live e a voz de síntese já usada no Plantão. Não girar a chave de identidade durante a implantação. Conferir que o único ingresso de produção é o Fly Proxy, que estabelece `Fly-Client-IP`. O backend rejeita a criação de sessões se o IP estiver ausente ou inválido em produção. Outro proxy exige adaptação antes de ativar. O `Dockerfile` limita cada mensagem WebSocket a 1 MiB (`--ws-max-size`). A API valida as mensagens depois da leitura pelo servidor ASGI e aplica um custo mínimo por frame, inclusive a pacotes PCM minúsculos.
3. Em homologação, habilitar `FIRST_CONVERSATION_ENABLED=true` e definir `FIRST_CONVERSATION_DAILY_CAP`, entre 1 e 5000. O padrão de 100 emissões em 24 horas permite até 200 minutos de mídia, mais síntese de dois clipes fixos por worker. Ajustar para o piloto antes de ligar. Conferir áudio nativo, encerramento, histórico e saldo com conta de teste, com e sem carteira. Só então habilitar a entrada no app.
4. Em caso de indisponibilidade, desligar primeiro a entrada no app e a chave da API. Preservar sessões, tempo contabilizado e dados de histórico. A mudança de esquema é aditiva.

## Contrato

- `GET /api/first-conversation/greeting/welcome.wav` ou `goal.wav` retorna áudio da Flua com frases fixas. Não envia nome ou texto do aluno ao serviço de síntese.
- `POST /api/first-conversation/session` após consentimento e permissão do microfone. Corpo com `installationId` UUIDv4 aleatório persistente, `goal` em `interview`, `travel`, `conversation`, `beginner` ou `advanced`, e `consentVersion` igual a `first-conversation-v1`. Resposta com `sessionId`, `maxSeconds` 120, `provider` gemini, `model`, `mediaRelay` true, `clientSecret` iniciado por `fc1.` e `claimToken`. Não incluir tokens em URLs, análise de eventos ou logs. O código 409 indica uso anterior, 429 indica limite, 422 indica dados inválidos e 503 indica indisponibilidade.
- `WS /api/first-conversation/live`. Primeira mensagem `{"ticket":"fc1.…"}`, depois o setup normal do Gemini. A API usa a configuração própria e aceita um único resgate em 30 segundos. Esperar `setupComplete`, depois enviar o comando `start` como `clientContent` do papel user com `turnComplete=true`. Também existem `hint`, `repeat` e `translate`, até 12 comandos no total. PCM16 mono de 16 kHz com `activityStart` e `activityEnd`, conforme o Plantão. Não há reconexão com o mesmo ticket. O servidor corta a mídia com relógio monotônico em até 120 segundos após o setup upstream, sem depender de mensagens de contagem do app.
- `POST /api/first-conversation/claim` com JWT da conta e corpo `{"sessionId":"…","claimToken":"…"}`. Até 24 horas após emissão, depois de encerrar. Retorna `{"claimed":true,"goal":"interview"}`. Validação do JWT e da conta confirmada no banco. A repetição pela mesma conta é idempotente. Outra conta, dados inválidos ou prazo vencido recebem 403. Um vínculo enquanto o servidor fecha a sessão pode receber 503 e ser repetido. Apenas os segundos medidos são contabilizados no benefício gratuito compartilhado. Sem confirmação final do servidor, após 125 segundos a vinculação considera o limite conservador de 120 segundos. Não debita recargas, franquia de assinante, XP ou testes de aulas.
- Somente após confirmação de salvar, o app autenticado envia as falas ao `POST /api/plantao/summaries` usual com `firstConversation=true`. Basta uma fala do aluno se houver o vínculo conferido. O histórico armazena o resumo e não o áudio ou a transcrição. Para quem sai antes da vinculação, o fluxo de convidado não guarda falas no banco.

## Limites

O identificador de instalação não comprova identidade. Os limites entre réplicas são aplicados pelo PostgreSQL antes da chamada ao provedor. Uma instalação pode ativar uma conversa em 30 dias, com até três emissões em 24 horas para cobrir falhas de conexão. Cada IP ou prefixo IPv6 /64 admite até dez emissões em 24 horas. Uma rede compartilhada pode atingir esse teto. O teto global protege a operação mesmo se forem usados novos identificadores. Ele conta só as conversas iniciadas e as emissões dos últimos 90 segundos ainda abertas: um código sem uso não gasta a vez dos outros. Cada rede tem também até dez pedidos por minuto, na emissão e na conexão. Reinstalar, mudar de rede ou não vincular a conversa pode impedir correlação por pessoa. Considerar atestado nativo do dispositivo antes de ampliar o volume.

A tabela temporária guarda os identificadores de rede e instalação em forma de HMAC, resumos criptográficos dos tokens, cenário, versão de consentimento, marcas temporais e, quando houver, o vínculo com a conta. A admissão seguinte remove linhas com mais de 30 dias. Ao desligar por prazo longo, agendar a limpeza administrativa de linhas vencidas. Excluir a conta remove o vínculo, o histórico e o uso individual. O registro agregado de benefícios continua sujeito à política de retenção existente.

## Validação local

No backend, executar `python -m pytest tests/test_first_conversation.py tests/test_first_greeting.py`. No repositório do site, usar um banco PostgreSQL temporário vazio, socket privado local, nome `guest_<pid>_test`, sem acesso a dados reais. Na pasta `supabase`, executar em ordem as etapas abaixo com conexão local previamente configurada.

```sh
psql -Xv ON_ERROR_STOP=1 -f tests/fixtures/plantao_wallet.sql \
  -c 'create function public.update_updated_at_column() returns trigger language plpgsql as $$begin new.updated_at=now(); return new; end$$;' \
  -f migrations/20261211_plantao_sessions.sql \
  -f migrations/20261218000100_plantao_wallet.sql \
  -f migrations/20261221000100_first_conversation.sql \
  -f tests/first_conversation.test.sql
python3 tests/first_conversation.concurrent.py
```

## Antes de ampliar o piloto

- Limitar também por prefixo IPv6 maior (/56 ou /48): um só assinante tem centenas de redes /64.
- Tirar da memória as chaves vencidas do limitador (`app/core/rate_limit.py`), que hoje só crescem.
