# Transactional Outbox e integração com a Evolution API

Este documento registra o incidente de duplicidade no envio de notificações,
as causas encontradas no `NotificationService` e no
`EvolutionStatusRepository`, as correções aplicadas e as limitações conhecidas
da Evolution API.

## Incidente observado

Em produção, uma mesma notificação foi enviada três vezes e recebeu três
`message_id` distintos da Evolution API. A aplicação continuou usando o
`message_id` da primeira tentativa e reconciliou o status das tentativas
seguintes contra esse identificador antigo. Também foi comprovado que mensagens
enviadas a grupos (`@g.us`) podem chegar ao destino mesmo quando a Evolution
registra `ERROR` ou permanece em `PENDING`.

## Bugs, causas e correções

### 1. `message_id` antigo reutilizado entre tentativas

**Causa:** `__dispatch_one()` não limpava o identificador antes de um novo
`POST`, e `__mark_accepted()` só atribuía `message_id` quando o campo ainda
estava vazio (`if message_id and not notification.message_id`). Em uma nova
tentativa com outro `message_id`, o valor antigo era preservado; em uma
tentativa sem identificador, o valor da tentativa anterior continuava disponível
para reconciliação. Além disso, a busca por conteúdo precisava usar a janela da
tentativa atual (`last_attempt_at`), e não a data de criação da notificação.

**Evidência:** `services/notification_service.py` — antigo
`__dispatch_one()`/`__mark_accepted()`; fluxo de `__reconcile_one()` chamando
`get_status(notification.message_id)`.

**Solução:**

- `__dispatch_one()` limpa `notification.message_id` no início de cada
  tentativa.
- `__mark_accepted()` substitui `message_id` pelo identificador retornado na
  tentativa atual, inclusive por `None` quando a resposta não traz ID.
- Resultados incertos (`Timeout`, `ConnectionError` ambíguo, HTTP 5xx) e
  respostas sem ID não são reconciliados com o ID de uma tentativa anterior.
- A busca por texto usa `last_attempt_at` (ou `created_at` como fallback) menos
  `NOTIFICATION_RECONCILIATION_GRACE_SECONDS`, respeitando a janela temporal da
  tentativa atual.

### 2. `DELIVERY_ACK` ausente no mapeamento e na precedência

**Causa:** o mapeamento de status não reconhecia `DELIVERY_ACK` e o repositório
considerava apenas `DELIVERED`, `READ` e `PLAYED` como confirmação de entrega.

**Evidência:** `NotificationService.__EVOLUTION_STATUS_MAP` e
`EvolutionStatusRepository.__TERMINAL_STATUSES`.

**Solução:** `DELIVERY_ACK` é mapeado para `DELIVERED` e passa a fazer parte
das confirmações terminais, com precedência sobre `PENDING`, `SERVER_ACK` e
`ERROR` no repositório. `SERVER_ACK` continua sendo apenas confirmação de
recebimento pelo servidor, não de entrega efetiva.

### 3. `__mark_accepted()` não atribuía `ERROR` antes do retry

**Causa:** quando a resposta HTTP era aceita mas informava `status=ERROR` ou
`FAILED`, o método agendava nova tentativa sem atualizar o status da
notificação, deixando o registro em um estado anterior/inconsistente.

**Solução:** para conversas individuais, `__mark_accepted()` atribui
explicitamente `status=ERROR` antes de `__schedule_retry_or_alert()`. Para
grupos, o resultado ambíguo é tratado como `UNKNOWN` (ver item 4).

### 4. `ERROR` em grupos tratado como ausência de entrega

**Causa:** ao reconciliar `ERROR` em um grupo, a aplicação agendava retries
automáticos como se a mensagem não tivesse sido entregue. Na prática, a
Evolution pode registrar `ERROR` mesmo após a mensagem chegar ao grupo.

**Evidência:** relato de produção de mensagens recebidas no grupo com status
`ERROR`/`PENDING`; lógica de `__reconcile_unknown()` e `__reconcile_tracked()`
agendando retries para `mapped_status == ERROR`.

**Solução:** para destinatários `@g.us`, resultados `ERROR`/`FAILED` são
convertidos em `UNKNOWN`, com próximo check agendado e alerta para verificação
manual, sem reenvio automático indiscriminado. Para conversas individuais, o
comportamento de `ERROR` com backoff permanece. Mensagens `PENDING` em grupos
continuam sendo acompanhadas até `DELIVERY_ACK`/`DELIVERED`/`READ`/`PLAYED` ou
até o alerta de staleness.

### 5. Falhas de conexão e timeout tratadas de forma homogênea

**Causa:** qualquer `requests.ConnectionError` era classificado como falha
definitiva (`ERROR`), mesmo quando a conexão podia cair depois do envio da
requisição. `ConnectTimeout`, por outro lado, ocorre antes de estabelecer a
conexão.

**Solução:**

- **Definitivamente anteriores ao envio** (`ConnectTimeout`, erros de resolução/
  conexão recusada/SSL antes do POST) → `ERROR` com backoff.
- **Resultado incerto** (`Timeout`/`ReadTimeout`, `ConnectionError` sem
  evidência de falha pré-envio, HTTP 5xx sem resposta confiável, exceções
  inesperadas) → `UNKNOWN`, reconciliado antes de qualquer reenvio.
- HTTP 4xx definitivo continua como `ERROR`.

### 6. Limite máximo de tentativas ignorado para `QUEUED`

**Causa:** a consulta de `dispatch()` limitava `attempts < NOTIFICATION_MAX_ATTEMPTS`
apenas para linhas em `ERROR`; linhas em `QUEUED` com `attempts` já no limite
ainda podiam ser enviadas.

**Solução:** a condição `attempts < NOTIFICATION_MAX_ATTEMPTS` foi aplicada a
toda a consulta de dispatch, cobrindo tanto `QUEUED` quanto `ERROR`.

## Regras preservadas

- Backoff exponencial com base e teto configuráveis.
- Expiração por `NOTIFICATION_MAX_AGE_HOURS` com alerta (`max_age_alerted_at`).
- Reconciliação por `message_id` e fallback por conteúdo com janela temporal.
- Controle de concorrência (`FOR UPDATE SKIP LOCKED` no PostgreSQL).
- Prevenção de duplicidade por constraints únicas e estado da notificação.
- Limite máximo de tentativas e alertas persistentes.

## Limitações conhecidas da Evolution API

- Em grupos (`@g.us`), `ERROR` ou `PENDING` não comprovam ausência de entrega;
  a mensagem pode ter sido recebida mesmo com esses status.
- `SERVER_ACK` indica apenas que o servidor recebeu a mensagem; não é prova de
  entrega ao destinatário. `DELIVERY_ACK`, `READ` e `PLAYED` são confirmações
  mais fortes.
- Os status podem chegar com atraso ou não ser gravados dependendo das flags
  `DATABASE_SAVE_*` e da configuração da instância.
- A reconciliação lê as tabelas `Message` e `MessageUpdate`; sem acesso ou sem
  registros persistidos, o resultado é indeterminado e permanece `UNKNOWN`.
- O conteúdo salvo pode sofrer normalizações da Evolution; a busca por texto é
  um fallback e pode não encontrar a mensagem. Por isso o resultado sem ID é
  tratado com janela temporal e sem uso de IDs antigos.
- Não há tabela de histórico de tentativas nesta versão: a notificação guarda
  apenas o `message_id` da tentativa mais recente. A auditoria de tentativas
  anteriores depende dos logs e do banco da Evolution.

## Recuperação segura da notificação ID 1 (IN BCB nº 793)

> **Não executar sem confirmação humana de que a mensagem não foi recebida e
> sem backup.** Este procedimento não faz parte do deploy nem deve ser rodado
> automaticamente.

1. Confirmar no grupo/WhatsApp que a IN BCB nº 793 não foi recebida.
2. Conferir no banco da aplicação que o ID 1 corresponde à normativa correta e
   registrar o estado atual (status, `attempts`, `message_id`, timestamps).
3. Fazer backup da linha (ou dump da tabela) antes de qualquer alteração.
4. Em uma transação, bloquear apenas a linha ID 1 com `SELECT ... FOR UPDATE`,
   validar a normativa vinculada e atualizar somente essa linha:
   `status='QUEUED'`, `attempts=0`, `message_id=NULL`, `last_error` descritivo,
   `next_attempt_at=NOW()`, `created_at=NOW()` (para não expirar pelo
   `NOTIFICATION_MAX_AGE_HOURS`), limpando `alerted_at`,
   `max_age_alerted_at` e `delivered_at`. Confirmar que exatamente uma linha foi
   afetada e comitar.
5. Acompanhar o dispatch/reconciliação e confirmar o novo `message_id` e o
   recebimento no grupo. Não reenviar manualmente pela Evolution API.

Detalhes operacionais e SQL de exemplo estão em
[Runbook Evolution](../operacao/runbook-evolution.md).
