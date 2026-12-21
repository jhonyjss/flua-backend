# Webhook de homologação das recargas

O Worker `flua-rc-sandbox` recebe notificações do RevenueCat em `POST /revenuecat`. A integração [flua-plantao-sandbox](https://app.revenuecat.com/projects/bf7d5858/integrations/webhooks/whintgra5dfa55f6984474286f8c29a8679cf47) deve permanecer em **Sandbox only**, com Non-subscription purchase, Cancellation e Refund reversed. A conexão de produção continua separada. Não inclua credenciais de produção neste Worker.

## Limites

- O receptor é independente da API da carteira. Não libera acesso, não guarda usuários, não solicita estornos e não altera o saldo. O evento TEST responde 200 sem gravar linha. Para validar o saldo, confira também a carteira do usuário de testes no ambiente isolado.
- Aceita apenas os pares de ID e loja configurados no código e as compras avulsas de 20 e 60 minutos. Uma reversão de estorno é válida somente no iOS. O Test Store e eventos de produção são ignorados.
- As linhas guardam HMACs do evento e da transação, loja, minutos, tipo e horários. O agendamento diário remove entregas com mais de 14 dias. Uma entrega repetida com o mesmo ID é descartada. Conte transações distintas e compare os tipos e a ordem temporal. O valor em minutos identifica o produto, inclusive em estornos. Não some as linhas como créditos.
- O Worker e o D1 usam a franquia da conta Cloudflare existente. Verifique o consumo no painel antes de testes de volume. Não há limite financeiro individual configurado aqui. Não altere o limite global da conta para este ensaio.

## Validação

Execute neste diretório com Node 22.13 ou superior e Wrangler 4. O arquivo de configuração aponta para o D1 exclusivo do sandbox. O banco vazio é criado uma única vez, e o schema pode ser reaplicado.

```sh
node --test worker.test.mjs
pnpm dlx wrangler deploy --dry-run
pnpm dlx wrangler d1 execute flua-rc-sandbox --remote --command="SELECT store,minutes,kind,COUNT(DISTINCT order_hash) AS orders FROM deliveries GROUP BY store,minutes,kind"
```

Na primeira publicação, aplique `schema.sql` com `wrangler d1 execute flua-rc-sandbox --remote --file schema.sql`. Configure dois segredos independentes com valores aleatórios de pelo menos 32 bytes cada, usando o cofre do Worker. `RC_AUTH` é o cabeçalho completo, com prefixo Bearer e espaço, também cadastrado no RevenueCat. `TX_KEY` é exclusiva do Worker e permite correlacionar compra e estorno. Trocar essa chave quebra a correlação com o histórico anterior. Não salve credenciais no repositório. Em atualizações normais use `pnpm dlx wrangler deploy` mantendo os segredos existentes.

Após cada publicação use **Send test event** e confirme **Response 200**. Valide compra, estorno e recompra de cada pacote com contas de teste nas duas lojas. Verifique o tipo de pagamento de teste antes de confirmar. Interrompa se aparecer uma forma de pagamento real. Para suspender este receptor, desative somente a conexão de sandbox no painel do RevenueCat.
