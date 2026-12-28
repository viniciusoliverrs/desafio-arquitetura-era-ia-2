# INC-04: Custo com IA mais que triplicou sem nenhum erro

- **Relato original:** [incidents/INC-04-custo-sem-erro.md](../../incidents/INC-04-custo-sem-erro.md)
- **ADR da correção:** [ADR-0003 — Prefixo estático no system prompt para prompt caching](../adr/0003-prefixo-estatico-no-system-prompt-para-prompt-caching.md)
- **Itens da suíte:** `inc04-prompt-caching-prefixo-reaproveitado`

## Reprodução na aplicação recebida

```bash
curl -s -X POST localhost:8090/admin/reset

curl -s localhost:8000/ask -H "Authorization: Bearer tok-daniela" -H "Content-Type: application/json" \
  -d '{"question": "Qual a operadora do plano de saúde?"}'

curl -s localhost:8000/ask -H "Authorization: Bearer tok-daniela" -H "Content-Type: application/json" \
  -d '{"question": "As férias coletivas são descontadas do saldo?"}'

curl -s "localhost:8090/admin/calls?last=10"
```

## O que foi observado

Nas duas chamadas consecutivas `task: "answer"` registradas em `GET /admin/calls`:

```json
[
  {
    "model": "gpt-fake-large",
    "task": "answer",
    "status": 200,
    "input_tokens": 1643,
    "cached_tokens": 0,
    "output_tokens": 41,
    "cost_usd": 0.0045175,
    "duration_ms": 1369
  },
  {
    "model": "gpt-fake-large",
    "task": "answer",
    "status": 200,
    "input_tokens": 1657,
    "cached_tokens": 0,
    "output_tokens": 35,
    "cost_usd": 0.0044925,
    "duration_ms": 1315
  }
]
```

Ambas tiveram `cached_tokens: 0`, cobrando 100% dos ~1.650 tokens de entrada a US$ 2,50/1M (~US$ 0,0045 por chamada, ~1,35 s de latência), mesmo com o manual estático (`MANUAL`) superando o limite mínimo de 1.024 tokens do prompt caching do provider. O aumento de custo registrado no incidente começou exatamente em `2026-08-12`, data da alteração registrada em `app/CHANGELOG.md`.

## Causa no código

- **`app/assistant/prompt.py` (linhas 69–71):** a função `system_prompt()` insere o timestamp dinâmico `now` no **início** da mensagem `system`, antes do texto estático `MANUAL`:
  ```python
  def system_prompt() -> str:
      now = datetime.now(BRT).isoformat()
      return f"Data e hora atual: {now}\n\n{MANUAL}"
  ```
- Como o prompt caching do provider (`provider-fake/app/main.py`, `cached_tokens_for`) funciona por **match de prefixo exato** a partir do primeiro caractere serializado (`<|system|>\nData e hora atual: ...`), o timestamp mutável na primeira linha invalida o prefixo comum imediatamente (~30 caracteres), zerando `cached_tokens` em todas as chamadas e aumentando tanto o custo quanto a latência proporcional aos tokens não cacheados.
