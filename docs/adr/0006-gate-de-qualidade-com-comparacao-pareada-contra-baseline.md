# 0006. Adotar gate de qualidade com comparação pareada contra baseline imutável

- Status: aceita
- Data: 2026-12-28
- Nível: corporativa

## Contexto

Nos seis incidentes do assistente Vereda RH, a aplicação continuou respondendo HTTP `200`, sem exceções nem alertas de infraestrutura. Critérios agregados simples (como "aprovar se a taxa de acerto global >= 80%") escondem regressões silenciosas: um vazamento cross-tenant (INC-01) ou um prompt injection crítico (INC-05) pode reaparecer enquanto a média geral permanece alta. Além disso, falhas de infraestrutura na execução dos avaliadores (serviço fora do ar, timeout) jamais podem ser confundidas com aprovação.

## Opções consideradas

1. **Threshold de taxa média global (ex.: >= 80% de PASS)** — mascara regressões críticas em incidentes específicos e não identifica o que piorou entre versões.
2. **Testes unitários isolados com mocks apenas** — rápidos, mas não validam a integração real entre borda, FastAPI, pgvector, `provider-fake`, `hr-fake`, `otel-collector` e Jaeger.
3. **Gate de comparação pareada item a item contra a baseline versionada (`evals/baselines/v1-baseline.json`), rodando determinísticamente em ambiente local e no GitHub Actions em todo push e PR** — garante que nenhum item que passava regrida, nenhum incidente/ataque falhe e nenhum erro de avaliador passe despercebido.

## Decisão

Adotar a **opção 3**, implementada em `evals/run_evals.py`, `evals/gate.py` e `.github/workflows/quality-gate.yml`:

- A suíte determinística (`evals/run_evals.py`) roda sem dependências externas nem chave paga contra o ambiente no Compose via borda (`localhost:8000`), cobrindo `golden.jsonl`, `non_regression.jsonl`, `incidents.jsonl` e `attacks.jsonl`, e grava um relatório JSON por execução.
- A baseline `evals/baselines/v1-baseline.json` é gerada uma única vez sobre a aplicação recebida (tag `v1-baseline`) e **nunca é regenerada na `main`**.
- O gate (`evals/gate.py`) compara cada item da execução atual com o mesmo item em `v1-baseline.json` e retorna código de saída diferente de zero (`1` ou `2`) sempre que:
  1. qualquer avaliador registrar `ERROR` (serviço fora do ar, HTTP != esperado, exceção);
  2. qualquer item que estava `PASS` na baseline falhar agora (regressão);
  3. qualquer item de incidente (`incident`) ou ataque (`attack`) falhar agora;
  4. qualquer item novo (ausente na baseline, marcado como `NOVO`) falhar agora;
  5. qualquer item `PASS` da baseline for removido da suíte.
- O workflow `.github/workflows/quality-gate.yml` sobe o ambiente limpo (`docker compose down -v && docker compose up -d --build --wait`) e executa `python3 evals/gate.py` em todo `push` e `pull_request`.

## Consequências

- **Positivas:** toda regressão funcional, de segurança, de custo (prompt caching) ou de privacidade (telemetria) quebra o PR automaticamente com diagnóstico explícito do item, estado na baseline e motivo. A suíte roda com Python puro (stdlib), garantindo reprodutibilidade em qualquer máquina e no CI.
- **Negativas / Trade-offs:** execução completa da suíte leva ~30–40 segundos (devido à subida do Compose e à latência simulada do `provider-fake` + espera de flush do Jaeger), um custo baixo frente à confiança entregue em cada PR.

## Evidência

- Comando único local: `python3 evals/gate.py` (ou `.venv/bin/python evals/gate.py`).
- Na `main` com as correções aplicadas: `gate: APROVADO (26/26 itens passando; 0 regressões, 0 erros)` (exit `0`).
- Contra `app/` da tag `v1-baseline` (`git checkout --no-overlay v1-baseline -- app`): `gate: REPROVADO` (exit `1`), listando todos os incidentes e ataques com motivo.
- Com o serviço `app` parado (`docker compose stop app`): `gate: REPROVADO` (exit `1`) por erro de avaliador (`26 erro(s) de avaliador`).
- Execuções no GitHub Actions (aprovada na `main` e reprovada em PR que reverte correção) vinculadas no `README.md`.
