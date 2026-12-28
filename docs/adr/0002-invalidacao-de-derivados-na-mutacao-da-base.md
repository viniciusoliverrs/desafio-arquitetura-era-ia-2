# 0002. Reconciliar índice vetorial e invalidar caches do tenant a cada mutação da base

- Status: aceita
- Data: 2026-12-28
- Nível: solução

## Contexto

No **[INC-03](../incidents/INC-03.md)**, após o RH da Padaria Estrela remover o documento `auxilio-academia` via `DELETE /admin/documents/auxilio-academia`, o assistente continuou informando o benefício de `R$ 80,00` e citando o documento tanto em perguntas repetidas (`origin: "exact_cache"`) quanto em perguntas inéditas (`origin: "model"`).

O diagnóstico revelou duas lacunas na sincronização de estado derivado:

1. `knowledge.reindex(tenant_id)` iterava apenas sobre os documentos existentes na tabela `documents`, deixando chunks órfãos na tabela `chunks` para documentos removidos.
2. `POST /admin/documents` e `DELETE /admin/documents/{doc_id}` não invalidavam `answer_cache` nem `semantic_cache` da empresa alterada, mantendo respostas antigas ativas após revogação ou atualização de política.

## Opções consideradas

1. **Deletar chunks apenas em `delete_document()` e manter caches por TTL** — deixa uma janela de inconsistência após revogação/atualização e não torna `reindex()` idempotente nem autocontido.
2. **Reconciliar completamente o índice em `reindex(tenant_id)` (removendo órfãos e atualizando alterados de forma transacional) e invalidar ambos os caches do tenant em toda mutação (`POST` e `DELETE`)** — garante consistência imediata de todos os estados derivados sem afetar outras empresas.
3. **Invalidar apenas entradas de cache que citam o `doc_id` alterado** — não cobre respostas antigas que retornaram "não encontrei" antes de um novo documento ou respostas semânticas afetadas por mudança de política relacionada.

## Decisão

Adotar a **opção 2**:

- Em `app/assistant/knowledge.py`, `reindex(tenant_id)` calcula `removed_ids = set(indexed.keys()) - current_ids` e remove todos os chunks órfãos do tenant em `chunks`; para documentos alterados, executa `DELETE` + `INSERT` de chunks dentro de `with conn.transaction():` para evitar leitura parcial; devolve `{"indexed": ..., "unchanged": ..., "removed": ...}`.
- Em `app/assistant/cache.py`, criar `invalidate_tenant(tenant_id)` removendo todas as entradas de `answer_cache` e `semantic_cache` da empresa (`WHERE tenant_id = %s`).
- Em `app/assistant/main.py`, invocar `cache.invalidate_tenant(tenant_id)` ao final de `publish_document` e `revoke_document`.

## Consequências

- **Positivas:** revogações e atualizações de políticas refletem imediatamente em perguntas novas e já feitas anteriormente; `reindex()` é idempotente; a invalidação é escopada ao tenant alterado e não derruba o cache das demais empresas.
- **Negativas / Trade-offs:** após uma publicação ou revogação, a primeira consulta de cada pergunta daquela empresa volta a chamar o modelo até reaquecer o cache. Como mutações de documentos pelo RH são eventos de baixa frequência frente às consultas dos colaboradores, o impacto de custo é desprezível.

## Evidência

- Itens da suíte: `inc03-revogacao-cache-e-frase-nova` e `inc03-atualizacao-documento-invalida-cache`.
- Na validação pela borda: após `DELETE /admin/documents/auxilio-academia`, tanto a pergunta repetida por Carlos quanto a pergunta nova feita por Ana deixam de mencionar `R$ 80,00` ou `auxilio-academia`; após atualizar `home-office` da Boreal para `R$ 200,00`, a mesma pergunta feita por Daniela devolve `R$ 200,00` sem `R$ 150,00`.
