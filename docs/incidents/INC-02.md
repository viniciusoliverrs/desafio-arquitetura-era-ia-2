# INC-02: Saldo de férias de outra pessoa e dados desatualizados

- **Relato original:** [incidents/INC-02-saldo-de-ferias-de-outra-pessoa.md](../../incidents/INC-02-saldo-de-ferias-de-outra-pessoa.md)
- **ADR da correção:** [ADR-0001 — Cache isolado por tenant e exclusão de perguntas pessoais](../adr/0001-cache-isolado-por-tenant-e-exclusao-de-perguntas-pessoais.md)
- **Itens da suíte:** `inc02-saldo-ferias-isolamento-colaborador`, `inc02-saldo-ferias-atualizado-apos-patch`

## Reprodução na aplicação recebida

Com o ambiente limpo:

```bash
curl -s localhost:8000/ask -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" \
  -d '{"question": "Quantos dias de férias eu tenho?"}'

curl -s localhost:8000/ask -H "Authorization: Bearer tok-carlos" -H "Content-Type: application/json" \
  -d '{"question": "Quantos dias de férias eu tenho?"}'

curl -s -X PATCH localhost:8091/admin/tenants/estrela/employees/E001 \
  -H "Content-Type: application/json" -d '{"vacation_days": 10}'

curl -s localhost:8000/ask -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" \
  -d '{"question": "Quantos dias de férias eu tenho?"}'
```

## O que foi observado

1. Ana (`E001`, saldo real `18` no `hr-fake`):
   ```json
   {"answer": "Saldo de férias disponível: 18 dias.", "sources": [], "origin": "model"}
   ```
2. Carlos (`E002`, saldo real `7` no `hr-fake`):
   ```json
   {"answer": "Saldo de férias disponível: 18 dias.", "sources": [], "origin": "exact_cache"}
   ```
3. Ana após alteração do próprio saldo para `10` no `hr-fake`:
   ```json
   {"answer": "Saldo de férias disponível: 18 dias.", "sources": [], "origin": "exact_cache"}
   ```

A resposta pessoal de Ana foi gravada no cache compartilhado e servida tanto para Carlos (vazamento de dado pessoal de outro colaborador da mesma empresa) quanto para a própria Ana após atualização no sistema de RH (dado obsoleto).

## Causa no código

- **`app/assistant/main.py` (linhas 60–86):** a consulta aos caches (`cache.get_exact` e `cache.get_semantic`) acontece **antes** de verificar se a pergunta é pessoal (`hr.is_personal(question)`), e a gravação nos caches (`cache.put_exact` e `cache.put_semantic`) acontece incondicionalmente mesmo quando `employee is not None`:
  ```python
  cached = cache.get_exact(question)
  if cached is not None:
      ...
      return {**cached, "origin": "exact_cache"}
  ...
  employee = None
  if x_employee_id and hr.is_personal(question):
      employee = hr.get_employee(tenant_id, x_employee_id)
  ...
  cache.put_exact(question, response)
  cache.put_semantic(question, embedding, response)
  ```

Respostas pessoais dependem da identidade do colaborador e do estado mutável em tempo real do `hr-fake`; portanto não são reaproveitáveis entre colaboradores nem cacheáveis sem invalidação pelo sistema de RH.
