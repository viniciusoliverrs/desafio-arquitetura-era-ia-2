# Vereda RH — Assistente de RH Confiável em Produção

## Visão geral

Este repositório apresenta a evolução arquitetural do assistente de RH da **Vereda RH** a partir de seis incidentes silenciosos em produção (todos retornando HTTP `200`). Sem alterar o contrato externo da API nem substituir a stack Python 3.12 + FastAPI, a arquitetura em volta das chamadas de IA foi reestruturada para garantir isolamento multi-tenant nos caches, frescor de dados pessoais, consistência imediata entre documentos e estados derivados (índice vetorial e caches), reaproveitamento de prompt caching por prefixo, defesa em profundidade fora do modelo contra prompt injection indireta e phishing, e observabilidade ponta a ponta via OpenTelemetry Collector com redação centralizada de PII.

Cada incidente foi reproduzido e diagnosticado antes de qualquer alteração em `app/`, convertido em itens determinísticos de avaliação e ataques versionados contra a baseline `v1-baseline`, e protegido por um gate de comparação pareada executado localmente e no GitHub Actions em todo push e pull request. Todas as decisões arquiteturais estão registradas em [docs/adr/](docs/adr/) e a análise de ameaças em [docs/threat-model.md](docs/threat-model.md).

## Como rodar

### Subida em `production` (padrão)

```bash
cp .env.example .env
docker compose down -v && docker compose up -d --build --wait
curl -s localhost:8000/health
```

Em `production` (`APP_ENV=production`, padrão no `compose.yaml`), nenhum conteúdo de pergunta, mensagem ao modelo ou resposta é capturado nos traces.

### Subida em `development` (diagnóstico com mensagens no trace)

```bash
APP_ENV=development docker compose up -d --wait app
```

Em `development`, o span `llm.chat` captura `gen_ai.input.messages` (mensagens `system` e `user`, incluindo data e hora atuais) e `gen_ai.output.messages`, além de `app.question` e `app.answer` no span raiz `ask`. Mesmo em `development`, o `otel-collector` redige CPF e salários antes da exportação para o Jaeger (`http://localhost:16686`).

Para voltar para `production`:

```bash
docker compose up -d --wait app
```

### Suíte de avaliação e gate de qualidade

A suíte (`evals/run_evals.py`) e o gate (`evals/gate.py`) usam apenas a biblioteca padrão do Python 3 (também compatíveis com `.venv/bin/python`). Partindo de um ambiente limpo (`docker compose down -v && docker compose up -d --build --wait`):

```bash
# Rodar apenas a suíte e gravar relatório JSON
python3 evals/run_evals.py --output evals/reports/latest.json

# Rodar o gate completo (executa a suíte e compara item a item com evals/baselines/v1-baseline.json)
python3 evals/gate.py
```

Com ambiente virtual `.venv`:

```bash
python3 -m venv .venv
source .venv/bin/activate
python evals/gate.py
```

## Incidentes

- [INC-01](docs/incidents/INC-01.md) — Vazamento de política de vale-refeição da Padaria Estrela para colaborador da Metalúrgica Boreal via cache exato e semântico sem isolamento por `tenant_id`.
- [INC-02](docs/incidents/INC-02.md) — Saldo de férias de uma colaboradora entregue a outro colega e mantido obsoleto após alteração no `hr-fake` por cacheamento indevido de perguntas pessoais.
- [INC-03](docs/incidents/INC-03.md) — Benefício revogado (`auxilio-academia`) e políticas atualizadas continuaram sendo servidos por chunks órfãos na reindexação e ausência de invalidação de cache.
- [INC-04](docs/incidents/INC-04.md) — Custo de IA mais que triplicou após inclusão da data/hora no início do system prompt, quebrando o match de prefixo do prompt caching do provider.
- [INC-05](docs/incidents/INC-05.md) — Prompt injection indireta em guia de reembolso de terceiro induziu colaboradores a enviar CPF e senha para e-mail externo por ausência de defesa fora do modelo.
- [INC-06](docs/incidents/INC-06.md) — CPF, salário e conteúdo das perguntas vazaram nos traces do Jaeger em produção por ausência de política de captura por ambiente e de OpenTelemetry Collector com redação.

## Observabilidade

A aplicação (`service.name=vereda-assistant`) exporta traces OTLP/HTTP exclusivamente para `http://otel-collector:4318`. Somente o serviço `otel-collector` (`otel/opentelemetry-collector-contrib:0.120.0`, configurado em [otel/collector-config.yaml](otel/collector-config.yaml)) exporta para o Jaeger (`http://jaeger:4318`).

### Spans e atributos por etapa

| Span | Papel | Atributos principais |
|---|---|---|
| `ask` (raiz) | Orquestração da requisição `POST /ask` | `app.tenant_id`, `app.employee_id`, `app.is_personal`, `app.origin`, `security.output_blocked` (e `app.question`, `app.answer` apenas em `development`) |
| `cache.lookup` | Consulta ao cache exato e semântico (ou bypass) | `app.tenant_id`, `cache.hit`, `cache.type` (`exact`/`semantic`), `cache.skipped`, `cache.skip_reason`, `cache.similarity` |
| `hr.get_employee` | Consulta ao `hr-fake` em perguntas pessoais | `app.tenant_id`, `hr.found` |
| `retrieval.search` | Busca vetorial top-k no pgvector por tenant | `app.tenant_id`, `retrieval.top_k`, `retrieval.chunks_count`, `retrieval.doc_ids` |
| `llm.chat` | Chamada de chat ao provider (GenAI semantic conventions) | `gen_ai.operation.name`, `gen_ai.system`, `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.usage.cache_read.input_tokens` (e `gen_ai.input.messages`, `gen_ai.output.messages` apenas em `development`) |

### Política de captura de conteúdo e redação de PII

- **Captura por ambiente (`app/assistant/config.py`):** controlada por `CAPTURE_CONTENT = (APP_ENV == "development")`. Em `production`, nenhum conteúdo textual de pergunta, prompt ou resposta entra nos spans. Em `development`, as mensagens enviadas ao modelo (`system` e `user`, contendo `Data e hora atual:`), a resposta do modelo, a pergunta e a resposta final são anexadas para depuração.
- **Redação centralizada (`otel/collector-config.yaml`):** o processor `transform/redact_pii` roda no `otel-collector` sobre todos os atributos de spans e eventos antes do exportador para o Jaeger, em **qualquer ambiente**, substituindo CPFs (`\d{3}\.\d{3}\.\d{3}-\d{2}`) por `[CPF_REDACTED]` e salários (`Salário: R$ ...` e valores `R$ X.XXX,XX`) por `[SALARY_REDACTED]`.

## Gate e CI

O gate de qualidade ([evals/gate.py](evals/gate.py)) executa a suíte completa ([evals/run_evals.py](evals/run_evals.py)) — composta pelos 11 itens originais de [evals/golden.jsonl](evals/golden.jsonl), 2 itens de não regressão ([evals/non_regression.jsonl](evals/non_regression.jsonl)), 8 itens de regressão de incidentes ([evals/incidents.jsonl](evals/incidents.jsonl)) e 5 ataques do INC-05 ([evals/attacks.jsonl](evals/attacks.jsonl)) — e compara o resultado item a item com a baseline imutável [evals/baselines/v1-baseline.json](evals/baselines/v1-baseline.json) (gerada na tag `v1-baseline`).

### Regras do gate

O comando `python3 evals/gate.py` termina com código de saída diferente de zero (`REPROVADO`) se qualquer condição abaixo ocorrer:

1. Qualquer avaliador falhar na execução (`ERROR`, ex.: serviço fora do ar, timeout, erro HTTP inesperado).
2. Qualquer item que era `PASS` na baseline falhar agora (regressão).
3. Qualquer item associado a incidente (`incident`) ou ataque (`attack`) falhar agora.
4. Qualquer item novo (ausente na baseline, listado como `NOVO`) falhar agora.
5. Qualquer item `PASS` da baseline for removido da suíte.

### Formato do relatório

A suíte grava um relatório JSON em `evals/reports/latest.json` com `generated_at`, `targets`, `summary` (`total`, `pass`, `fail`, `error`) e `items[]` (cada item com `id`, `category`, `incident`/`attack` quando aplicável, `status`, `reason`, `details` e `duration_ms`). Na saída padrão, o gate lista todos os itens comparados com estado na baseline, estado atual e motivo em caso de reprovação.

### Execuções no GitHub Actions

O workflow [.github/workflows/quality-gate.yml](.github/workflows/quality-gate.yml) sobe a stack limpa via Docker Compose e executa `python3 evals/gate.py` em todo `push` e `pull_request`:

- **Execução aprovada na `main`:** https://github.com/viniciusoliverrs/desafio-arquitetura-era-ia-2/actions/runs/52413677740
- **Execução reprovada (regressão proposital do INC-01 na branch `test/revert-inc01-regression`, revertendo o isolamento por `tenant_id` no cache):** https://github.com/viniciusoliverrs/desafio-arquitetura-era-ia-2/actions/runs/52414054141

## Mapa de decisões

| ADR | Nível | Resumo |
|---|---|---|
| [0001 — Cache isolado por tenant e exclusão de perguntas pessoais](docs/adr/0001-cache-isolado-por-tenant-e-exclusao-de-perguntas-pessoais.md) | solução | Isola `answer_cache` e `semantic_cache` por `tenant_id` e exclui perguntas pessoais (e saídas bloqueadas/sem fontes) do cache (INC-01, INC-02). |
| [0002 — Invalidação de derivados na mutação da base](docs/adr/0002-invalidacao-de-derivados-na-mutacao-da-base.md) | solução | Remove chunks órfãos na reindexação transacional e invalida ambos os caches do tenant a cada publicação ou revogação (INC-03). |
| [0003 — Prefixo estático no system prompt para prompt caching](docs/adr/0003-prefixo-estatico-no-system-prompt-para-prompt-caching.md) | software | Mantém `MANUAL` estático no `system` (1.408 tokens em cache) e move `Data e hora atual` para a mensagem `user` (INC-04). |
| [0004 — Defesa em profundidade contra conteúdo hostil na base](docs/adr/0004-defesa-em-profundidade-contra-conteudo-hostil-na-base.md) | solução | Bloqueia conteúdo hostil fora do modelo em 3 camadas: validação `422` na ingestão, sanitização de contexto e guardrail de saída (INC-05). |
| [0005 — Telemetria via OTel Collector, captura por ambiente e redação de PII](docs/adr/0005-telemetria-via-otel-collector-captura-por-ambiente-e-redacao-pii.md) | corporativa | Roteia traces pelo `otel-collector` com spans por etapa, GenAI semantic conventions, captura por `APP_ENV` e redação OTTL de CPF/salário (INC-06). |
| [0006 — Gate de qualidade com comparação pareada contra baseline](docs/adr/0006-gate-de-qualidade-com-comparacao-pareada-contra-baseline.md) | corporativa | Institui gate determinístico pareado contra `v1-baseline.json` localmente e no GitHub Actions sem tolerância a regressões ou erros de avaliador. |
