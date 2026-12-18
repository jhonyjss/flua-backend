# Homologação de voz da carteira do Plantão

**Manter as vendas desativadas até comprovar o encerramento da mídia e a duração faturada.** O servidor conhece a reserva e o relógio do banco. A conexão de áudio vai diretamente do aparelho ao provedor. A resposta de `/api/plantao/finish` comprova o fechamento contábil.

## O que muda com a carteira v1

| Provedor | Limite solicitado pela API | O que ainda precisa de validação |
| --- | --- | --- |
| Gemini Live | Uma utilização. Até 30 s para abrir a sessão, limitados pelo saldo da reserva. `expireTime` corresponde ao saldo restante na emissão, sem a margem legada de 30 s. | O [SDK do Google](https://googleapis.github.io/js-genai/release_docs/interfaces/types.CreateAuthTokenConfig.html) documenta a rejeição de mensagens após o prazo e considera opcional o fechamento do socket. A retomada pode reutilizar o token. Verificar o último áudio gerado e a duração faturada. |
| OpenAI Realtime | `expires_after` entre 10 e 30 s conforme o saldo, inclusive depois de falha do Gemini. Dez segundos é o mínimo do provedor. | A [API de credenciais](https://developers.openai.com/api/reference/resources/realtime/subresources/client_secrets/methods/create/) permite novas chamadas com a mesma chave durante a validade. Uma chamada já aberta pode continuar após a expiração. |

A validade começa na emissão. A cobrança depende da conexão confirmada. Com poucos segundos restantes, o Gemini pode expirar durante a negociação da mídia. Verificar que uma falha antes de conectar devolve toda a reserva. Sem confirmação de encerramento, os provedores podem continuar processando mídia mesmo após a devolução do saldo.

## Medição em 18 de dezembro de 2026

**OpenAI Realtime. O limite da credencial falhou como mecanismo de corte de áudio.** A API local em `47e561a` emitiu a credencial de Plantão com `walletVersion=1` e 19 s de saldo sintético. O teste isolado usou WebRTC com o modelo configurado, uma faixa de silêncio e uma única solicitação de voz, sem microfone, aluno ou transação de loja. Para reproduzir a perda de controle do aplicativo, o cliente de teste manteve a conexão aberta ao esgotar o saldo.

| Etapa | Medição |
| --- | --- |
| Abertura do canal | 14,43 s depois de receber a credencial |
| Pedido de voz | 20 s após abrir o canal, 1 s além do saldo |
| Resposta | O provedor iniciou a resposta 35,29 s depois da credencial e a completou em 38,53 s. A conexão recebeu áudio. O uso informado incluiu 14 tokens de áudio de saída. |
| Encerramento | O teste chamou o [desligamento do provedor](https://developers.openai.com/api/reference/resources/realtime/subresources/calls/methods/hangup/) e confirmou HTTP 200 e canal fechado. O Plantão ainda não executa esse controle no servidor. |

O ensaio demonstra geração de áudio depois do prazo mesmo contando os 19 s somente a partir da conexão. Não mede valor faturado nem débito de uma conta real. Uma tentativa anterior sem áudio não comprovou o corte. Antes de liberar, repetir com desligamento controlado pelo servidor, inclusive no encerramento antecipado, na perda das atualizações e na troca de provedor. Comparar o tempo de reserva e os relatórios do provedor.

**Gemini Live. Resultado inconclusivo.** A rotina de ensaio usou a configuração de voz do serviço, a validade da carteira e dados sintéticos. O serviço de credenciais retornou HTTP 200. A tentativa curta terminou por tempo esgotado. Em outra tentativa com o prazo de conexão do aplicativo, o canal de diagnóstico perdeu comunicação após a resposta da emissão. A conexão de diagnóstico foi encerrada após o limite do ensaio. Não foi possível medir o último áudio nem obter evidência de que o provedor rejeitou mensagens após a expiração. Repetir em rede estável e com a versão candidata.

## Verificação local sem consumo externo

Com dependências já instaladas ou disponíveis no cache, rodar na raiz do backend.

```sh
uv run --offline --python 3.12 --with-requirements requirements-dev.txt python -m pytest \
  tests/test_plantao_wallet.py tests/test_plantao_purchases.py tests/test_plantao_gemini.py \
  tests/test_gemini_live.py tests/test_realtime.py tests/test_seguranca_voz.py
```

Os transportes simulam voz, moderação, lojas e Supabase. Para validar o banco separadamente, usar um PostgreSQL vazio e descartável. No repositório do site, executar via `psql -X -v ON_ERROR_STOP=1` os arquivos abaixo, em ordem.

1. `supabase/tests/fixtures/plantao_wallet.sql`
2. `supabase/migrations/20261218000100_plantao_wallet.sql`
3. `supabase/migrations/20261218000200_plantao_wallet_commerce.sql`
4. `supabase/tests/plantao_wallet.test.sql`
5. `supabase/tests/plantao_wallet_commerce.test.sql`

## Verificação com provedores

1. Usar contas sintéticas, base isolada, credenciais de teste próprias e orçamento de voz autorizado. Configurar `APP_ENV=staging` e `PLANTAO_PACKS_ENVIRONMENT=SANDBOX`. A simulação de compra na loja não cobre o custo do provedor de voz. Para testar apenas mídia, manter `PLANTAO_PACKS_ENABLED=false`.
2. Com áudio sintético, repetir em cada provedor com reservas de 1, 19 e 43 segundos. Testar também retomada e troca do Gemini para a OpenAI com o mesmo `sessionId`. Medir a demora até conectar e comparar a duração da conexão com o débito do banco.
3. Testar encerramento antecipado, esgotamento, segundo plano, perda de conexão, perda apenas do canal de atualização de saldo e encerramento inesperado do app. Conferir a liberação da reserva após a rotina de limpeza. Uma sessão conectada pode consumir até 45 s após a última atualização válida, limitada ao saldo reservado.
4. Guardar apenas provedor, cenário, tempos relativos de conexão, última atualização, fechamento, último áudio e consumo reportado pelo provedor. Omitir tokens, SDP, áudio, transcrições, tópicos e dados pessoais. Tratar áudio gerado depois do encerramento, cobrança além da reserva ou evidência insuficiente como impedimentos à ativação.

Para garantir o desligamento da OpenAI pelo servidor, a API precisa negociar o SDP, guardar o identificador devolvido em `Location` e chamar [hangup](https://developers.openai.com/api/reference/resources/realtime/subresources/calls/methods/hangup/) ao encerrar ou expirar a reserva. Isso exige controle durável de chamadas, recuperação após falhas e adaptação do app. O fluxo de sala de aula em `app/services/classroom/realtime_connection.py` já usa esse protocolo. Para o Gemini, se a expiração não controlar a mídia de forma suficiente, avaliar um intermediário WebSocket que o servidor possa fechar.
