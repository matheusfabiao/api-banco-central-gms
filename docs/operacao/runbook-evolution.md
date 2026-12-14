# Runbook — Evolução e recuperação manual de notificação

## Sintomas comuns

- Notificação duplicada no grupo com múltiplos `message_id`.
- Mensagem recebida no grupo enquanto a notificação permanece `PENDING`,
  `ERROR` ou `UNKNOWN`.
- Reenvios automáticos repetidos após `ERROR` em grupo.
- Notificação antiga bloqueada por `NOTIFICATION_MAX_AGE_HOURS`.

## Verificação segura (somente leitura)

```sql
-- Estado da notificação e da normativa vinculada
SELECT n.id, n.bcb_normative_id, n.cvm_normative_id, n.recipient,
       n.status, n.attempts, n.message_id, n.next_attempt_at,
       n.last_attempt_at, n.delivered_at, n.created_at, n.last_error
FROM notifications n
LEFT JOIN bcb_normatives b ON b.id = n.bcb_normative_id
WHERE n.id = 1;

-- No banco da Evolution, verificar as confirmações dos IDs conhecidos
SELECT "keyId", status
FROM "MessageUpdate"
WHERE "keyId" IN ('<message_id_1>', '<message_id_2>');
```

Lembrar que `SERVER_ACK` e `PENDING` não comprovam ausência de entrega em
grupos; `ERROR` também não. A confirmação de ausência deve ser feita pelo
grupo/WhatsApp antes de qualquer replay.

## Recuperação exclusiva da notificação ID 1 (IN BCB nº 793)

Executar somente após confirmação explícita de que a IN BCB nº 793 não foi
recebida, com backup prévio e janela de manutenção/observação:

```sql
BEGIN;

-- 1) Registrar o estado anterior para auditoria
SELECT id, status, attempts, message_id, last_error, created_at
FROM notifications
WHERE id = 1
FOR UPDATE;

-- 2) Validar que o ID 1 é a IN BCB nº 793 esperada
SELECT n.id, b.title, b.number
FROM notifications n
JOIN bcb_normatives b ON b.id = n.bcb_normative_id
WHERE n.id = 1;

-- 3) Reenfileirar somente essa linha
UPDATE notifications
SET status = 'QUEUED',
    attempts = 0,
    message_id = NULL,
    last_error = 'Manual replay after confirming non-delivery (IN BCB 793)',
    next_attempt_at = NOW(),
    created_at = NOW(),
    delivered_at = NULL,
    alerted_at = NULL,
    max_age_alerted_at = NULL
WHERE id = 1
  AND status IN ('ERROR', 'UNKNOWN', 'PENDING', 'SERVER_ACK');

-- Deve retornar exatamente 1 linha; caso contrário, ROLLBACK.
COMMIT;
```

Após o commit, acompanhar os logs de dispatch/reconciliação e confirmar o novo
`message_id` e o recebimento no grupo. Não chamar a Evolution API manualmente
para não criar duplicidade fora do outbox.
