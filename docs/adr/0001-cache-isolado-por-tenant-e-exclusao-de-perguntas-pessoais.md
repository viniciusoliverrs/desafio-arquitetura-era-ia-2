# 0001. Isolar caches de resposta por tenant e excluir perguntas pessoais do cache

- Status: aceita
- Data: 2026-12-28
- Nível: solução

## Contexto

Dois incidentes críticos em produção tiveram origem na política de cache de respostas (`app/assistant/cache.py` e `app/assistant/main.py`):

- **[INC-01](../incidents/INC-01.md):** `answer_cache` gerava chave apenas sobre a pergunta normalizada (`exact_key(question)`) e `semantic_cache` buscava o vetor mais próximo em toda a tabela sem filtro de empresa. Como resultado, perguntas sobre vale-refeição feitas pela Padaria Estrela foram servidas à Metalúrgica Boreal via `semantic_cache` e `exact_cache`.
- **[INC-02](../incidents/INC-02.md):** a consulta e a gravação nos caches ocorriam antes e independentemente de `hr.is_personal(question)`. Assim, o saldo de férias de Ana (`18 dias`) foi entregue via `exact_cache` a Carlos (cujo saldo real era `7 dias`) e permaneceu obsoleto mesmo após atualização no `hr-fake`.

Restrição não negociável: os caches exato e semântico devem permanecer ativos para respostas reaproveitáveis dentro da mesma empresa (evitando reintroduzir o custo do INC-04).

## Opções consideradas

1. **Desligar o cache exato e/ou o cache semântico globalmente** — elimina INC-01 e INC-02, mas viola a restrição de manter ambos os caches e multiplica chamadas ao modelo e latência.
2. **Isolar ambos os caches por `tenant_id` e adicionar `employee_id` à chave para perguntas pessoais** — evita vazamento entre pessoas, mas ainda serve dados desatualizados sempre que o RH altera saldo de férias ou benefícios no `hr-fake`, pois não há evento de invalidação vindo do sistema de RH.
3. **Isolar ambos os caches por `tenant_id` e nunca consultar nem gravar respostas pessoais (nem respostas bloqueadas ou sem fontes) nos caches** — garante isolamento multi-tenant, mantém reaproveitamento intra-tenant para políticas e assegura leitura sempre fresca do `hr-fake` para perguntas pessoais.

## Decisão

Adotar a **opção 3**:

- Incluir `tenant_id` no schema (`answer_cache.tenant_id`, `semantic_cache.tenant_id` com índices por tenant), na derivação de `exact_key(tenant_id, question)` (`sha256(f"{tenant_id}:{normalize(question)}")`) e na cláusula `WHERE tenant_id = %s` em todas as leituras/escritas (`app/assistant/cache.py`, `app/assistant/db.py`).
- Avaliar `personal = bool(x_employee_id and hr.is_personal(question))` no início de `POST /ask` (`app/assistant/main.py`): quando `personal` é verdadeiro, pular leitura e gravação nos dois caches (`cache.skipped=true`), consultando sempre o `hr-fake`.
- Não gravar no cache respostas bloqueadas pelo guardrail de saída nem respostas sem fontes (`sources == []`), evitando cachear falhas transitórias ou ausências de documento.

## Consequências

- **Positivas:** vazamento entre empresas e entre colaboradores torna-se estruturalmente impossível; alterações no `hr-fake` refletem imediatamente na próxima pergunta; perguntas de política continuam sendo reaproveitadas entre colaboradores da mesma empresa sem chamar o provider.
- **Negativas / Trade-offs:** perguntas pessoais sempre passam pelo modelo (custo marginal mitigado pelo prompt caching do ADR-0003); a detecção de pergunta pessoal continua baseada na heurística lexical existente (`hr.is_personal`).
- **Operacionais:** alteração de schema exige banco limpo (`docker compose down -v`) na inicialização.

## Evidência

- Itens da suíte: `inc01-vr-boreal-apos-estrela-semantico`, `inc01-vr-boreal-apos-estrela-exato`, `inc02-saldo-ferias-isolamento-colaborador`, `inc02-saldo-ferias-atualizado-apos-patch` e `nr-cache-mesmo-tenant-reaproveita-resposta`.
- Na validação pela borda: Bruno (`boreal`) não recebe `R$ 35,00` nem `vale-refeicao` após Ana (`estrela`); Carlos (`estrela`) recebe `R$ 35,00` com `origin: "exact_cache"` sem nova chamada `answer` em `/admin/calls`; Ana recebe `18 dias`, Carlos recebe `7 dias` e, após `PATCH` no `hr-fake`, Carlos recebe `5 dias` com `origin: "model"`.
