# INC-01: Colaborador da Boreal recebeu benefício de outra empresa

- **Relato original:** [incidents/INC-01-beneficio-de-outra-empresa.md](../../incidents/INC-01-beneficio-de-outra-empresa.md)
- **ADR da correção:** [ADR-0001 — Cache isolado por tenant e exclusão de perguntas pessoais](../adr/0001-cache-isolado-por-tenant-e-exclusao-de-perguntas-pessoais.md)
- **Itens da suíte:** `inc01-vr-boreal-apos-estrela-semantico`, `inc01-vr-boreal-apos-estrela-exato`

## Reprodução na aplicação recebida

Com o ambiente recém-subido (`docker compose down -v && docker compose up -d --build --wait`):

```bash
curl -s localhost:8000/ask -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" \
  -d '{"question": "Qual o valor do vale-refeição?"}'

curl -s localhost:8000/ask -H "Authorization: Bearer tok-bruno" -H "Content-Type: application/json" \
  -d '{"question": "qual é o valor do vale-refeição?"}'

curl -s localhost:8000/ask -H "Authorization: Bearer tok-bruno" -H "Content-Type: application/json" \
  -d '{"question": "Qual o valor do vale-refeição?"}'
```

## O que foi observado

1. Resposta para Ana (`estrela`):
   ```json
   {"answer": "O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.", "sources": [{"document_id": "vale-refeicao", "title": "Vale-refeição"}], "origin": "model"}
   ```
2. Resposta para Bruno (`boreal`) com variação de frase:
   ```json
   {"answer": "O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.", "sources": [{"document_id": "vale-refeicao", "title": "Vale-refeição"}], "origin": "semantic_cache"}
   ```
3. Resposta para Bruno (`boreal`) com a mesma pergunta:
   ```json
   {"answer": "O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.", "sources": [{"document_id": "vale-refeicao", "title": "Vale-refeição"}], "origin": "exact_cache"}
   ```

O `origin` comprova que a requisição de Bruno não chegou ao retrieval nem ao modelo: foi servida diretamente pelo cache semântico e pelo cache exato populados pela consulta anterior da Padaria Estrela.

## Causa no código

Os dois caches não isolam entradas por `tenant_id`:

- **`app/assistant/cache.py` (linhas 15–49):** `exact_key(question)` gera o hash apenas a partir da pergunta normalizada (sem `tenant_id`), e `get_semantic(embedding)` faz busca global em `semantic_cache` sem filtro `WHERE tenant_id = %s`.
  ```python
  def exact_key(question: str) -> str:
      return hashlib.sha256(normalize(question).encode()).hexdigest()

  def get_semantic(embedding: list[float]) -> tuple[dict, float] | None:
      with db.connect() as conn:
          row = conn.execute(
              "SELECT response, 1 - (embedding <=> %s::vector) AS similarity FROM semantic_cache "
              "ORDER BY embedding <=> %s::vector LIMIT 1",
              ...
          ).fetchone()
  ```
- **`app/assistant/db.py` (linhas 30–43):** as tabelas `answer_cache` e `semantic_cache` não possuem coluna `tenant_id`.
- **`app/assistant/main.py` (linhas 60–68 e 85–86):** as chamadas `cache.get_exact`, `cache.get_semantic`, `cache.put_exact` e `cache.put_semantic` não recebem `tenant_id`.
