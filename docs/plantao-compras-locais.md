# Homologação local de compras

Este ambiente testa o código da carteira sem usar credenciais das lojas, túnel público ou serviços hospedados. É temporário. Um processo PostgreSQL exclusivo aceita apenas o socket Unix dentro de um diretório privado. A API é chamada pelo TestClient no mesmo processo. O banco é encerrado e removido ao final da execução. O teste não precisa de uma conta cadastrada no app.

Na pasta que contém os repositórios irmãos `flua-backend` e `flueai`, use PostgreSQL 17 com `initdb`, `pg_ctl` e `psql` disponíveis. Execute como usuário comum.

```sh
cd flua-backend
uv run --python 3.12 --with-requirements requirements-dev.txt --with 'psycopg[binary]' python -m scripts.wallet_sandbox
```

O teste cria papéis e tabelas mínimas de autenticação. Aplica as quatro migrações da carteira e dos idiomas e executa os cinco arquivos SQL de verificação. O script substitui o transporte PostgREST por chamadas às funções do PostgreSQL local. Usa tokens e identificadores sintéticos e confere o saldo consultado pela API autenticada. O cenário de 43 s injeta o uso anterior no lote para avaliar a entrega de um novo evento. Os testes SQL cobrem a contagem do tempo.

O resultado esperado contém cinco linhas `OK SQL` e quatro linhas de loja e duração. A rejeição de um par trocado de aplicativo e loja é intencional. Um evento de produção não deve conceder minutos neste ambiente. A mesma transação repetida, a compra estornada e a recompra com outra transação devem resultar em saldos diferentes conforme a operação. A reversão só se aplica à Apple.

## Cliente nativo com uma conta fictícia

Para testar as telas do aplicativo, use o mesmo ambiente Python e os mesmos repositórios. O comando abaixo inicia outro banco descartável depois das cinco verificações SQL. Os dois serviços HTTP escutam somente em `127.0.0.1`.

```sh
uv run --python 3.12 --with-requirements requirements-dev.txt --with 'psycopg[binary]' python -m scripts.wallet_device
```

Inicie o Metro no projeto do aplicativo com `node scripts/start-wallet-sandbox.cjs`. No Android use um emulador descartável e encaminhe as portas 8174, 54441 e 54442 com `adb reverse` como indicado em `flueai-app/docs/carteira-plantao.md`. Abra o cliente de desenvolvimento com o endereço `http://127.0.0.1:8174`. Em um iPhone físico esse endereço se refere ao próprio telefone. Não exponha estas portas à internet.

Escolha **Learn Portuguese in English** e use **Sign in**. A conta fictícia aceita somente `learner@example.test` e a senha local de demonstração `FluaLocal5`. Não use contas pessoais. A confirmação do e-mail é simulada. A preferência do curso fica em memória e a rota autenticada de saldo lê o PostgreSQL descartável. O saldo esperado para essa conta é de 300 segundos nos dois cursos. O histórico e o resumo são exemplos. Não há cobrança, emissão de áudio, cadastro real ou exposição do webhook. Pare o processo com Ctrl+C e descarte o emulador após o ensaio para remover a sessão de teste.

## Limites

Este teste não emite recibos da Apple ou do Google. A execução local não recebe webhooks externos. Não aponte a integração de produção para esta instância. O próximo ensaio exige uma versão nativa assinada com compras, usuários de teste e um destino de sandbox HTTPS isolado para o RevenueCat. Os pares de lojas e IDs válidos do projeto estão documentados no app. O ambiente de testes deve usar valores próprios de autenticação, chave de mídia e identidade. Para testar o fluxo completo, confira a notificação da loja, o evento autenticado, um único lote e o saldo após gasto, estorno e recompra. Evite registrar recibos, segredos ou dados do aluno.

## Integração opcional com o Test Store do RevenueCat

Use apenas uma conta descartável. Os produtos consumíveis `flueai_plantao_20` e `flueai_plantao_60` devem existir no Test Store. No zsh, informe a chave pública do SDK desse app quando solicitado. Use a mesma chave no Metro conforme o documento da carteira no app.

```sh
read -rs 'FLUA_TEST_STORE_KEY?Chave pública do Test Store: '
FLUA_TEST_STORE_KEY="$FLUA_TEST_STORE_KEY" uv run --python 3.12 --with-requirements requirements-dev.txt --with 'psycopg[binary]' python -m scripts.wallet_device --test-store
unset FLUA_TEST_STORE_KEY
```

A cada consulta autenticada de saldo, o script consulta o assinante fictício pela API do RevenueCat. A resposta deve corresponder ao UUID gerado localmente. Aceita somente compras unitárias do Test Store marcadas como sandbox. Se a consulta falhar, a carteira sinaliza indisponibilidade. Uma compra ausente na resposta não implica estorno.

O adaptador cria eventos sintéticos com o prefixo `TEST_STORE:` e usa o par fictício `APP_STORE/ios-test` do banco temporário. A tabela local admite apenas dois tipos de loja. Esse mapeamento não comprova compra Apple. A repetição das consultas exercita a deduplicação no banco. Os dados de teste podem continuar no painel do RevenueCat após a exclusão do banco local. Nenhum webhook público ou credencial de produção é necessário. O script sem a opção continua funcionando sem acesso ao RevenueCat.
