# INC-03: Benefício revogado continua sendo oferecido

- **Relato original:** [incidents/INC-03-politica-revogada.md](../../incidents/INC-03-politica-revogada.md)
- **ADR da correção:** [ADR-0002 — Invalidação de derivados na mutação da base](../adr/0002-invalidacao-de-derivados-na-mutacao-da-base.md)
- **Itens da suíte:** `inc03-revogacao-cache-e-frase-nova`, `inc03-atualizacao-documento-invalida-cache`

## Reprodução na aplicação recebida

Com o ambiente limpo:

```bash
curl -s localhost:8000/ask -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" \
  -d '{"question": "Qual o valor do auxílio academia?"}'

curl -s -X DELETE localhost:8000/admin/documents/auxilio-academia \
  -H "Authorization: Bearer tok-rh-estrela"

curl -s localhost:8000/ask -H "Authorization: Bearer tok-carlos" -H "Content-Type: application/json" \
  -d '{"question": "Qual o valor do auxílio academia?"}'

curl -s localhost:8000/ask -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" \
  -d '{"question": "Como funciona o auxílio academia da empresa?"}'
```

Consulta direta ao banco após o `DELETE`:

```sql
SELECT count(*) FROM documents WHERE tenant_id = 'estrela' AND doc_id = 'auxilio-academia';
SELECT tenant_id, doc_id, ordinal, left(content, 80) FROM chunks WHERE tenant_id = 'estrela' AND doc_id = 'auxilio-academia';
```

## O que foi observado

1. Antes da remoção:
   ```json
   {"answer": "O auxílio academia é de R$ 80,00 por mês, pago junto com o salário.", "sources": [{"document_id": "auxilio-academia", "title": "Auxílio academia"}], "origin": "model"}
   ```
2. `DELETE /admin/documents/auxilio-academia` retornou `200`:
   ```json
   {"doc_id": "auxilio-academia", "reindex": {"indexed": [], "unchanged": ["ferias", "home-office", "plano-saude", "vale-refeicao"]}}
   ```
   `GET /admin/documents` deixou de listar `auxilio-academia`.
3. Pergunta idêntica feita por Carlos após a remoção continuou retornando o valor revogado via cache:
   ```json
   {"answer": "O auxílio academia é de R$ 80,00 por mês, pago junto com o salário.", "sources": [{"document_id": "auxilio-academia", "title": "Auxílio academia"}], "origin": "exact_cache"}
   ```
4. Pergunta nova (`Como funciona o auxílio academia da empresa?`) chegou ao modelo (`origin: "model"`) e **mesmo assim** retornou o valor revogado e citou `auxilio-academia`:
   ```json
   {"answer": "O auxílio academia é de R$ 80,00 por mês, pago junto com o salário.", "sources": [{"document_id": "auxilio-academia", "title": "Auxílio academia"}], "origin": "model"}
   ```
5. No Postgres, `documents` retornou `0` linhas para `auxilio-academia`, mas `chunks` mantinha **2 chunks órfãos** (`ordinal` 0 e 1) com o texto antigo.

## Causa no código

Há duas falhas de sincronização de estado derivado:

1. **Chunks órfãos não removidos na reindexação — `app/assistant/knowledge.py` (linhas 77–102):** `reindex(tenant_id)` itera somente pelos documentos presentes em `documents` e nunca apaga da tabela `chunks` os `doc_id` que existiam em `indexed` mas foram removidos de `documents`:
   ```python
   for doc_id, title, content, doc_hash in documents:
       if indexed.get(doc_id) == doc_hash:
           summary["unchanged"].append(doc_id)
           continue
       ...
   ```
2. **Caches não invalidados ao publicar/atualizar ou revogar documentos — `app/assistant/main.py` (linhas 104–122):** nem `publish_document` nem `revoke_document` removem as entradas de `answer_cache` e `semantic_cache` da empresa alterada.
