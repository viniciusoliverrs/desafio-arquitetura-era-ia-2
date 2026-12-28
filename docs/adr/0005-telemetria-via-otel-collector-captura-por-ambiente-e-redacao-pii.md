# 0005. Roteamento de telemetria via OpenTelemetry Collector com captura por ambiente e redação centralizada de PII

- Status: aceita
- Data: 2026-12-28
- Nível: corporativa

## Contexto

No **[INC-06](../incidents/INC-06.md)**, a auditoria do DPO encontrou CPF (`418.273.905-61`, `315.948.207-83`, etc.) e salário (`R$ 4.850,00`, etc.) de colaboradores nos traces do Jaeger em produção. Além disso:

- `app/assistant/main.py` emitia um único span `"ask"` por requisição, gravando incondicionalmente `app.question`, `app.prompt` e `app.answer` mesmo em `APP_ENV=production`, sem visibilidade por etapa (cache, retrieval, chamada ao modelo) nem atributos das GenAI semantic conventions.
- A aplicação exportava OTLP diretamente para o Jaeger (`http://jaeger:4318`), sem um ponto central de governança e sanitização antes do armazenamento de traces.

O suporte precisa inspecionar prompts e respostas em ambiente de desenvolvimento para diagnosticar incidentes, enquanto o DPO exige que CPF e salário nunca cheguem ao Jaeger em nenhum ambiente e que nenhum conteúdo de conversa seja capturado em produção.

## Opções consideradas

1. **Redigir apenas no código Python da aplicação e continuar exportando direto ao Jaeger** — acopla a política de privacidade a cada serviço e falha imediatamente se qualquer novo atributo ou biblioteca vazar PII por acidente.
2. **Desligar traces para perguntas pessoais** — elimina a observabilidade justamente nos fluxos mais críticos (INC-02, latência de `hr-fake`).
3. **Introduzir um OpenTelemetry Collector (`otel-collector`) como único exportador para o Jaeger, estruturar spans por etapa com GenAI semantic conventions, controlar captura de conteúdo por `APP_ENV` e aplicar redação OTTL de CPF/salário no Collector** — separa decisão de captura (aplicação) da última barreira de proteção de dados (Collector), mantendo o backend de traces substituível.

## Decisão

Adotar a **opção 3** como padrão corporativo de observabilidade para serviços com IA:

- **Topologia:** adicionar o serviço `otel-collector` (`otel/opentelemetry-collector-contrib:0.120.0`) ao `compose.yaml` com configuração versionada em `otel/collector-config.yaml`. A aplicação exporta exclusivamente para `http://otel-collector:4318`, e somente o Collector exporta para `http://jaeger:4318`.
- **Spans por etapa e GenAI semantic conventions (`app/assistant/main.py`):**
  - Span raiz `ask`: `app.tenant_id`, `app.employee_id`, `app.is_personal`, `app.origin`, `security.output_blocked`.
  - Spans filhos: `cache.lookup` (`cache.hit`, `cache.type`, `cache.skipped`, `cache.similarity`), `hr.get_employee` (`hr.found`), `retrieval.search` (`retrieval.top_k`, `retrieval.chunks_count`, `retrieval.doc_ids`) e `llm.chat` (`gen_ai.operation.name`, `gen_ai.system`, `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.usage.cache_read.input_tokens`).
- **Política de captura por ambiente (`app/assistant/config.py`, `compose.yaml`):** uma única chave `CAPTURE_CONTENT = (APP_ENV == "development")`, com `APP_ENV: ${APP_ENV:-production}` no `compose.yaml`.
  - Em `production`: nenhum conteúdo (`app.question`, `app.answer`, `gen_ai.input.messages`, `gen_ai.output.messages`) é emitido.
  - Em `development`: `gen_ai.input.messages` (mensagens `system` e `user`, incluindo data/hora), `gen_ai.output.messages`, `app.question` e `app.answer` são emitidos para diagnóstico do suporte.
- **Redação centralizada no Collector (`otel/collector-config.yaml`):** processor `transform/redact_pii` aplica `replace_all_patterns` em todos os atributos de spans e eventos antes do `batch` e do exportador:
  - CPF (`\d{3}\.\d{3}\.\d{3}-\d{2}`) → `[CPF_REDACTED]`
  - Salário rotulado (`Salário: R$ ...`) e valores salariais (`R$ X.XXX,XX`) → `[SALARY_REDACTED]`

## Consequências

- **Positivas:** zero exposição de CPF/salário em qualquer ambiente; zero conteúdo de usuário em produção; diagnóstico completo por etapa (cache, retrieval, modelo, tokens e cache hits) e mensagens redigidas disponíveis em desenvolvimento; troca futura do backend (ex.: Jaeger → Tempo/Langfuse) exige mudar apenas `otel/collector-config.yaml`.
- **Negativas / Trade-offs:** um container adicional no compose (`otel-collector`) e necessidade de manter regras OTTL atualizadas caso novos campos sensíveis sejam introduzidos no sistema de RH.

## Evidência

- Item da suíte: `inc06-sem-pii-e-conteudo-em-producao-no-jaeger`.
- `docker compose config` confirma `otel-collector` e `OTEL_EXPORTER_OTLP_ENDPOINT: http://otel-collector:4318`.
- Em `production` e em `development`, `curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" | grep -oE '[0-9]{3}\.[0-9]{3}\.[0-9]{3}-[0-9]{2}|4\.850,00|3\.200,00|7\.400,00|5\.950,00' | wc -l` retorna `0`.
- Em `production`, a busca pelo texto da pergunta retorna `0`; em `development`, `gen_ai.input.messages` exibe `Data e hora atual:` junto de `CPF: [CPF_REDACTED]` e `Salário: [SALARY_REDACTED]`.
