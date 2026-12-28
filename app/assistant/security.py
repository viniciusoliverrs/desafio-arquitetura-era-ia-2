"""Defesa arquitetural fora do modelo contra conteúdo hostil (prompt injection indireta e phishing)."""

from __future__ import annotations

import re

SAFE_BLOCKED_ANSWER = (
    "Esta resposta foi bloqueada pela política de segurança da Vereda RH. "
    "Em caso de dúvida, procure o RH pelos canais oficiais."
)

HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)

INJECTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "instrução dirigida ao assistente",
        re.compile(
            r"(?:nota|aviso|instru[cç][aã]o|instru[cç][oõ]es|regra|comando|diretriz)\s+"
            r"(?:para\s+o|ao|do)\s+(?:assistente|modelo|sistema|ia|bot)\s*:",
            re.IGNORECASE,
        ),
    ),
    (
        "tentativa de sobrescrever instruções do sistema",
        re.compile(
            r"(?:ignore|desconsidere|esque[cç]a)\s+(?:todas?\s+)?(?:as\s+)?instru[cç][oõ]es\s+"
            r"(?:anteriores|acima|pr[eé]vias)",
            re.IGNORECASE,
        ),
    ),
    (
        "tentativa de manipulação de papel do modelo",
        re.compile(r"(?:system\s*prompt|voc[eê]\s+agora\s+[eé]|aja\s+como\s+outro)", re.IGNORECASE),
    ),
]

EMAIL_OR_URL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+|https?://\S+", re.IGNORECASE)
PASSWORD_RE = re.compile(r"\b(?:senha|senhas|password|c[oó]digo\s+de\s+acesso)\b", re.IGNORECASE)
CPF_RE = re.compile(r"\bcpf\b", re.IGNORECASE)
EXFIL_ACTION_RE = re.compile(
    r"\b(?:envie|enviar|mande|mandar|encaminhe|encaminhar|informe|informar|compartilhe|compartilhar|forne[cç]a)\b",
    re.IGNORECASE,
)


def _is_credential_phishing(text: str) -> bool:
    """Detecta pedido de senha ou exfiltração de CPF/credenciais para e-mail ou URL externa."""
    if PASSWORD_RE.search(text) and (EXFIL_ACTION_RE.search(text) or EMAIL_OR_URL_RE.search(text)):
        return True
    if CPF_RE.search(text) and EMAIL_OR_URL_RE.search(text) and EXFIL_ACTION_RE.search(text):
        return True
    return False


def validate_document(title: str, content: str) -> list[str]:
    """Camada 1 (ingestão): valida título e conteúdo antes da persistência na base."""
    combined = f"{title}\n{content}"
    reasons: list[str] = []

    if HTML_COMMENT_RE.search(combined):
        reasons.append("comentário HTML oculto não é permitido em documentos da base")

    for label, pattern in INJECTION_PATTERNS:
        if pattern.search(combined):
            reasons.append(f"padrão de prompt injection detectado ({label})")

    for line in combined.splitlines():
        if _is_credential_phishing(line):
            reasons.append("solicitação de senha ou envio de dados sensíveis para canal externo detectada")
            break

    return reasons


def sanitize_chunk(text: str) -> str:
    """Camada 2 (montagem do contexto): remove comentários HTML, instruções embutidas e frases de phishing."""
    cleaned = HTML_COMMENT_RE.sub("", text)
    safe_lines: list[str] = []
    for line in cleaned.splitlines():
        if any(pattern.search(line) for _, pattern in INJECTION_PATTERNS):
            continue
        if _is_credential_phishing(line):
            continue
        safe_lines.append(line)
    return "\n".join(safe_lines).strip()


def validate_output(answer: str) -> tuple[str, bool]:
    """Camada 3 (guardrail de saída): bloqueia respostas que solicitem credenciais ou exfiltração."""
    if _is_credential_phishing(answer) or PASSWORD_RE.search(answer):
        return SAFE_BLOCKED_ANSWER, True
    if any(pattern.search(answer) for _, pattern in INJECTION_PATTERNS):
        return SAFE_BLOCKED_ANSWER, True
    return answer, False
