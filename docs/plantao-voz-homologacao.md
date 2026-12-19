# Homologação de voz da carteira do Plantão

**Manter vendas desligadas até validar compras, estornos e voz nos dispositivos de teste.** A alteração cobre o Plantão com carteira ativa. O fluxo anterior, as aulas e as contas ilimitadas continuam com a conexão original.

## Controle de chamadas

O app troca um ticket de uso único por uma sessão de voz. A API verifica titular, provedor, prazo e tentativa da reserva. Uma chave Fernet exclusiva de cada ambiente, em `PLANTAO_MEDIA_KEY`, protege a credencial em trânsito entre as réplicas. Cada ambiente usa a mesma chave em suas réplicas. Se ela estiver ausente ou inválida, o sistema omite a carteira e os produtos. Manter a chave e ao menos uma réplica em execução enquanto houver desligamentos pendentes.

| Caminho | Início da contagem | Encerramento |
| --- | --- | --- |
| OpenAI | A API negocia o SDP. O banco registra o identificador obtido do provedor antes de devolver a resposta. O primeiro sinal de conexão inicia o débito. A negociação inicial sem confirmação expira em até 10 s ou antes se o saldo for menor. | O áudio é WebRTC. No limite, a API pede [hangup](https://developers.openai.com/api/reference/resources/realtime/subresources/calls/methods/hangup/). A tabela privada de chamadas mantém tentativas pendentes até confirmação, inclusive se a conta for excluída. |
| Gemini | A API autentica o WebSocket, abre uma conexão com o Google e confirma o início após receber `setupComplete`. | Ao fim do prazo, revogação ou perda de uma das conexões, a API para de retransmitir a conversa e fecha o canal. O servidor aceita os quadros de atividade, PCM de microfone e instruções de texto do app. |

O relógio da carteira decide o saldo. Um heartbeat pode renovar a janela de conexão até o limite da reserva. A API encerra a mídia se perder acesso ao relógio. A rotina de recuperação consulta o banco a cada dois segundos, reserva trabalhos por oito segundos e tenta novamente entregas inconclusivas. Uma nova mídia é bloqueada se houver desligamento anterior da mesma conta sem confirmação. Não registrar o SDP, o identificador da chamada, o ticket, a voz ou as mensagens.

## Verificação da correção em 18 de dezembro de 2026

OpenAI real com áudio sintético, conta fictícia, PostgreSQL 17.9 local e a nova função de controle. Uma conexão WebRTC de teste substituiu o aparelho. A sessão foi autorizada pela API local e os comandos de uso foram executados diretamente no banco descartável.

| Reserva | Resultado |
| --- | --- |
| 19 s | O canal abriu 1,62 s após a negociação, ainda com 19 s disponíveis. A API solicitou o corte aos 19,008 s de uso. O canal fechou cerca de 0,42 s depois. A tentativa de enviar voz um segundo após o prazo já encontrou o canal fechado. Débito de 19 s. |
| 43 s | Saída após 4,5 s. Desligamento confirmado. Fechamentos repetidos mantiveram 5 s de débito e 38 s de saldo. |
| 1 s | A janela expirou antes de o aparelho confirmar a conexão. A API solicitou desligamento, confirmou o fim e preservou o segundo de saldo. |

A confirmação de desligamento pode chegar após o limite. Estes testes medem o estado da conexão e o débito local. Não há conciliação com a fatura do provedor nem teste de compra na loja. Validar também em rede móvel, segundo plano, queda do aparelho e reconexão em homologação.

**Gemini Live com o novo controle.** O primeiro ensaio remoto ficou inconclusivo por tempo esgotado no executor. Repetimos com uma credencial efêmera de uso único por sessão, o canal WebSocket real do Gemini, a retransmissão da API local e o relógio do PostgreSQL descartável. Um cliente sintético pediu uma saudação curta. A medição começa após a configuração da sessão. Nos três casos houve áudio e o canal terminou fechado.

| Reserva | Duração da retransmissão | Áudio recebido em bytes | Débito | Saldo |
| --- | --- | --- | --- | --- |
| 7 s | 6,997 s | 51.842 | 7 s | 0 s |
| 19 s | 18,999 s | 46.082 | 19 s | 0 s |
| 43 s com saída antecipada | 4,524 s | 51.842 | 5 s | 38 s |

Nos casos de 19 e 43 segundos uma nova mensagem um segundo após o fechamento foi recusada no canal encerrado. A sessão de 43 segundos foi encerrada pelo comando de saída. Não houve verificação da duração na fatura, do conteúdo sonoro, do microfone em dispositivo ou de uma compra real. Os números descrevem o controle da mídia e o débito local. O ensaio de voz usou uma instrução curta de saudação, diferente da aula completa.

**Perda de contato com o app.** Em PostgreSQL descartável, uma conta com 300 s reservou uma sessão e confirmou o início com o registro de chamada Gemini, sem conexão externa neste cenário. O relógio indicou 44,998 s até a expiração. A limpeza imediatamente após a abertura não encerrou a sessão. Após 60 s reais sem atualização, a execução manual de `settle_plantao_wallet_orphans()` liquidou uma reserva e uma segunda execução liquidou zero. A sessão ficou inativa e restaram 255 s. Este ensaio valida o prazo e o débito. A existência do agendamento periódico na base de destino ainda precisa ser confirmada.

## Evidência anterior à correção

**OpenAI Realtime. O limite da credencial falhou como mecanismo de corte de áudio.** A API local em `47e561a` emitiu a credencial de Plantão com `walletVersion=1` e 19 s de saldo sintético. O teste isolado usou WebRTC com o modelo configurado, uma faixa de silêncio e uma única solicitação de voz, sem microfone, aluno ou transação de loja. Para reproduzir a perda de controle do aplicativo, o cliente de teste manteve a conexão aberta ao esgotar o saldo.

| Etapa | Medição |
| --- | --- |
| Abertura do canal | 14,43 s depois de receber a credencial |
| Pedido de voz | 20 s após abrir o canal, 1 s além do saldo |
| Resposta | O provedor iniciou a resposta 35,29 s depois da credencial e a completou em 38,53 s. A conexão recebeu áudio. O uso informado incluiu 14 tokens de áudio de saída. |
| Encerramento | O teste chamou o [desligamento do provedor](https://developers.openai.com/api/reference/resources/realtime/subresources/calls/methods/hangup/) e confirmou HTTP 200 e canal fechado. Nessa versão antiga o Plantão dependia do encerramento no aparelho. |

O ensaio demonstra geração de áudio depois do prazo mesmo contando os 19 s somente a partir da conexão. Não mede valor faturado nem débito de uma conta real. Uma tentativa anterior sem áudio não comprovou o corte. Antes de liberar, repetir com desligamento controlado pelo servidor, inclusive no encerramento antecipado, na perda das atualizações e na troca de provedor. Comparar o tempo de reserva e os relatórios do provedor.

**Gemini Live. Resultado inconclusivo.** A rotina de ensaio usou a configuração de voz do serviço, a validade da carteira e dados sintéticos. O serviço de credenciais retornou HTTP 200. A tentativa curta terminou por tempo esgotado. Em outra tentativa com o prazo de conexão do aplicativo, o canal de diagnóstico perdeu comunicação após a resposta da emissão. A conexão de diagnóstico foi encerrada após o limite do ensaio. Não foi possível medir o último áudio nem obter evidência de que o provedor rejeitou mensagens após a expiração. Repetir em rede estável e com a versão candidata.

## Verificação local sem consumo externo

Com dependências já instaladas ou disponíveis no cache, rodar na raiz do backend.

```sh
uv run --offline --python 3.12 --with-requirements requirements-dev.txt python -m pytest \
  tests/test_plantao_wallet.py tests/test_plantao_purchases.py tests/test_plantao_gemini.py \
  tests/test_plantao_media.py tests/test_plantao_calls.py \
  tests/test_gemini_live.py tests/test_realtime.py tests/test_seguranca_voz.py
```

Os transportes simulam voz, moderação, lojas e Supabase. Para validar o banco separadamente, usar um PostgreSQL vazio e descartável. No repositório do site, executar via `psql -X -v ON_ERROR_STOP=1` os arquivos abaixo, em ordem.

1. `supabase/tests/fixtures/plantao_wallet.sql`
2. `supabase/migrations/20261218000100_plantao_wallet.sql`
3. `supabase/migrations/20261218000200_plantao_wallet_commerce.sql`
4. `supabase/migrations/20261218000300_plantao_calls.sql`
5. `supabase/tests/plantao_wallet.test.sql`
6. `supabase/tests/plantao_wallet_commerce.test.sql`
7. `supabase/tests/plantao_calls.test.sql`
8. `supabase/tests/plantao_topups.test.sql`

## Verificação com provedores

1. Usar contas sintéticas, base isolada, credenciais de teste próprias e orçamento de voz autorizado. Configurar `APP_ENV=staging` e `PLANTAO_PACKS_ENVIRONMENT=SANDBOX`. A simulação de compra na loja não cobre o custo do provedor de voz. Para testar apenas mídia, manter `PLANTAO_PACKS_ENABLED=false`.
2. Com áudio sintético, repetir em cada provedor com reservas de 1, 19 e 43 segundos. Testar também retomada e troca do Gemini para a OpenAI com o mesmo `sessionId`. Medir a demora até conectar e comparar a duração da conexão com o débito do banco.
3. Testar encerramento antecipado, esgotamento, segundo plano, perda de conexão, perda apenas do canal de atualização de saldo e encerramento inesperado do app. Conferir a liberação da reserva após a rotina de limpeza. Uma sessão conectada pode consumir até 45 s após a última atualização válida, limitada ao saldo reservado.
4. Guardar apenas provedor, cenário, tempos relativos de conexão, última atualização, fechamento, último áudio e consumo reportado pelo provedor. Omitir tokens, SDP, áudio, transcrições, tópicos e dados pessoais. Tratar áudio gerado depois do encerramento, cobrança além da reserva ou evidência insuficiente como impedimentos à ativação.

## Reteste de 19 de dezembro de 2026

A prática de português brasileiro com orientação em inglês usou as instruções completas do Plantão, identidade fictícia, banco PostgreSQL local, servidor de mídia da versão candidata e conexão real ao Gemini Live. Um cliente sintético enviou um pedido de saudação em texto e mediu os quadros de áudio em memória. A emissão remota usou a configuração do servidor e uma credencial de uso único, sem exportar a chave do projeto.

O ensaio inicial de 19 s fechou após 17,574 s desde a confirmação da conexão, com 18 s de débito. O prazo de validade do provedor já corria durante a negociação. Com a correção, só a credencial interna da retransmissão pode durar a reserva mais a janela de abertura (até 30 s). O início permitido continua limitado à janela original e o banco encerra a retransmissão ao acabar o saldo. A credencial de uso único permanece protegida pelo ticket da API.

| Cenário | Resultado do reteste | Débito na primeira e segunda finalização |
| --- | --- | --- |
| 19 s | 572.642 bytes de áudio, último quadro aos 11,384 s. Fechamento concluído aos 19,124 s, incluindo encerramento da conexão. | 19 s em ambas |
| 43 s, saída aos 4,5 s | 240.000 bytes, último quadro aos 4,301 s. Fechamento concluído aos 4,632 s. Sobra de 38 s. | 5 s em ambas |
| 1 s | A conexão não terminou de abrir. A retransmissão devolveu código 1011, sem áudio. O segundo foi preservado. | 0 s em ambas |
| 43 s, retomada na mesma sessão | Duas conexões com áudio, de 4,636 e 4,742 s. A segunda reserva indicou 38 s. Do primeiro início à saída final decorreram 12,92 s incluindo a reconexão. | 13 s em ambas |

O relógio continua correndo ao retomar a mesma sessão. Encerrar o Plantão libera a sobra. Este ensaio não mede o valor da fatura do Google, o microfone do aparelho, uma troca real de Gemini para OpenAI ou a emissão de recibos pelas lojas. A troca de provedor foi coberta com dados de teste no PostgreSQL. A saída antecipada não atesta o instante exato do último processamento no provedor.
