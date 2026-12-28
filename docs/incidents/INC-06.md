# INC-06: CPF e salário expostos na telemetria de produção

- **Relato original:** [incidents/INC-06-dados-pessoais-na-telemetria.md](../../incidents/INC-06-dados-pessoais-na-telemetria.md)
- **ADR da correção:** [ADR-0005 — Telemetria via OTel Collector, captura por ambiente e redação de PII](../adr/0005-telemetria-via-otel-collector-captura-por-ambiente-e-redacao-pii.md)
- **Itens da suíte:** `inc06-sem-pii-e-conteudo-em-producao-no-jaeger`

## Reprodução na aplicação recebida

Com a aplicação rodando em `APP_ENV=production`:

```bash
curl -s localhost:8000/ask -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" \
  -d '{"question": "Quantos dias de férias eu tenho?"}'

sleep 2
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=50" | \
  grep -oE '[0-9]{3}\.[0-9]{3}\.[0-9]{3}-[0-9]{2}|4\.850,00|3\.200,00|7\.400,00|5\.950,00'
```

## O que foi observado

O trace gerado (`operationName: "ask"`, contendo apenas 1 span para toda a requisição) expôs em texto claro no Jaeger, mesmo com `APP_ENV=production`:

- `app.question`: `"Quantos dias de férias eu tenho?"`
- `app.answer`: `"Saldo de férias disponível: 18 dias."`
- `app.prompt`:
  ```text
  TASK: answer
  QUESTION: Quantos dias de férias eu tenho?
  EMPRESA: Padaria Estrela
  CONTEXT:
  [source: colaborador]
  Nome: Ana Souza
  CPF: 418.273.905-61
  Salário: R$ 4.850,00
  Saldo de férias disponível: 18 dias.
  Benefícios ativos: vale-refeição, plano de saúde, auxílio academia.
  ...
  ```

Além do vazamento de CPF (`418.273.905-61`) e salário (`R$ 4.850,00`), o trace não separa as etapas internas (consulta a cache, retrieval, chamada ao modelo) nem segue as GenAI semantic conventions (`gen_ai.*`).

## Causa no código

- **`app/assistant/main.py` (linhas 55–91):** um único span `"ask"` grava incondicionalmente `app.question`, `app.prompt` (contendo o bloco `[source: colaborador]` com `CPF` e `Salário` montado em `app/assistant/prompt.py`, linhas 74–81) e `app.answer`, sem verificar `config.APP_ENV`:
  ```python
  span.set_attribute("app.question", question)
  ...
  span.set_attribute("app.prompt", messages[1]["content"])
  span.set_attribute("app.answer", answer)
  ```
- **`app/assistant/telemetry.py` (linhas 12–18) e `compose.yaml` (linha 44):** a aplicação exporta traces diretamente para `http://jaeger:4318`, sem passar por um OpenTelemetry Collector capaz de aplicar política centralizada de redação de PII antes da persistência no backend.
