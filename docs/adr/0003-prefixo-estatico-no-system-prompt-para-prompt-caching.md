# 0003. Manter prefixo estático no system prompt e mover data/hora para a mensagem do usuário

- Status: aceita
- Data: 2026-12-28
- Nível: software

## Contexto

No **[INC-04](../incidents/INC-04.md)**, o custo médio diário com IA saltou de US$ 1,59 para US$ 5,43 a partir de `2026-08-12` (~3,4x) com o mesmo volume de chamadas (~1.200/dia) e sem aumento de erros. A mudança daquela data (`app/CHANGELOG.md`) inseriu `Data e hora atual: {now}` no **início** da mensagem `system` em `app/assistant/prompt.py`.

O prompt caching do provider (`provider-fake/app/main.py`, idêntico ao mecanismo de providers reais como OpenAI e Anthropic) opera por **match exato de prefixo** sobre a serialização das mensagens (`<|system|>\n...`), exigindo pelo menos `1.024` tokens idênticos (cobrados em blocos de `128` a US$ 0,25/1M em vez de US$ 2,50/1M — desconto de 90%). Como o timestamp mudava a cada requisição na primeira linha, o prefixo comum caía para ~30 caracteres (`cached_tokens = 0`).

Restrição não negociável: o modelo deve continuar recebendo a data e a hora atuais em toda chamada (feature de 12/08).

## Opções consideradas

1. **Remover a data e a hora do prompt** — restaura o prompt caching, mas viola a restrição de manter a feature de 12/08.
2. **Arredondar o timestamp para apenas a data (`AAAA-MM-DD`) no início do `system`** — recuperaria o cache dentro do mesmo dia, mas perderia a hora atual pedida pelo produto e quebraria o prefixo a cada virada de dia.
3. **Manter `MANUAL` 100% estático na mensagem `system` e mover `Data e hora atual: {now}` para a mensagem `user` (após `EMPRESA:`, antes de `CONTEXT:`)** — preserva a hora exata em toda chamada e garante um prefixo imutável compartilhado entre todas as empresas e colaboradores.

## Decisão

Adotar a **opção 3** em `app/assistant/prompt.py`:

- `system_prompt()` retorna exclusivamente o texto estático `MANUAL`.
- `build_messages()` inclui `Data e hora atual: {now}` no cabeçalho da mensagem `user`, logo após `EMPRESA:` e antes de `CONTEXT:`.

**Conta do prefixo e economia:**
- Prefixo serializado imutável (`<|system|>\n{MANUAL}\n<|user|>\nTASK: answer\nQUESTION: `): `5.803` caracteres ≈ `1.450` tokens (`>= 1.024`).
- Blocos cacheados (`floor(1450 / 128) * 128`): **`1.408` tokens** em cache por chamada consecutiva (de ~`1.650` tokens de entrada).
- Custo de entrada por chamada cai de `1650 * 2,50 / 1M = US$ 0,004125` para `(242 * 2,50 + 1408 * 0,25) / 1M = US$ 0,000957` (redução de ~77% no custo de entrada) e a latência simulada cai em ~`0,56 s` por chamada (`1408 * 0,4 ms`).

## Consequências

- **Positivas:** prompt caching volta a operar em todas as chamadas consecutivas ao modelo (inclusive entre tenants diferentes), reduzindo drasticamente custo e latência sem perder precisão de data e hora.
- **Negativas / Trade-offs:** nenhuma mudança de contrato; qualquer edição futura no início do `MANUAL` deve evitar valores dinâmicos antes da marca de 1.024 tokens.

## Evidência

- Item da suíte: `inc04-prompt-caching-prefixo-reaproveitado`.
- Em `GET /admin/calls` após duas perguntas consecutivas ao modelo, a segunda chamada `task: "answer"` registra `cached_tokens: 1408` (`>= 1024`).
- Em ambiente `development`, o span `llm.chat` no Jaeger exibe `Data e hora atual: <ISO-8601>` dentro de `gen_ai.input.messages`.
