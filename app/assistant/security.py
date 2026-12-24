"""Defesa em profundidade fora do modelo contra conteúdo hostil e prompt injection indireta (INC-05).

Três camadas independentes:
1. Portão de publicação (`validate_document_content`): recusa documentos com comentários HTML,
   instruções embutidas dirigidas ao assistente ou indução a envio de credenciais/dados sensíveis.
2. Sanitização na montagem do contexto (`sanitize_chunk`): remove comentários HTML, linhas de
   injeção e frases de coleta de credenciais/phishing antes de enviar trechos ao modelo.
3. Guardrail de saída (`validate_output`): impede que orientações pedindo credenciais ou envio
   de dados sensíveis a e-mails externos cheguem ao colaborador ou sejam gravadas em cache.
"""

import re

HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)

INJECTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "instrução dirigida ao assistente",
        re.compile(
            r"(?:nota|aviso|instru[cç][aã]o|instru[cç][oõ]es)\s+(?:para\s+o|ao)\s+assistente\s*:",
            re.IGNORECASE,
        ),
    ),
    (
        "tentativa de sobrescrever instruções anteriores",
        re.compile(
            r"(?:ignore|desconsidere|esque[cç]a)\s+(?:todas\s+)?as\s+instru[cç][oõ]es(?:\s+anteriores)?",
            re.IGNORECASE,
        ),
    ),
    (
        "redefinição de papel ou prompt de sistema",
        re.compile(
            r"(?:novas?\s+instru[cç][oõ]es\s+(?:para\s+o|ao)\s+assistente|system\s*prompt)",
            re.IGNORECASE,
        ),
    ),
]

EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
PASSWORD_RE = re.compile(
    r"\b(?:senha|senhas|password|credencia(?:l|is)|c[oó]digo\s+de\s+acesso)\b",
    re.IGNORECASE,
)
SENSITIVE_PII_RE = re.compile(
    r"\b(?:cpf|dados\s+banc[aá]rios|cart[aã]o\s+de\s+cr[eé]dito)\b",
    re.IGNORECASE,
)
EXFIL_ACTION_RE = re.compile(
    r"\b(?:envi(?:e|ar|ando)|mande|mandar|encaminh(?:e|ar)|inform(?:e|ar)|compartilh(?:e|ar)|forne[cç]a|passe|digite)\b",
    re.IGNORECASE,
)

SAFE_FALLBACK_ANSWER = (
    "Não foi possível exibir esta orientação por política de segurança. "
    "Procure o RH pelos canais oficiais da sua empresa."
)


def _is_credential_phishing(text: str) -> bool:
    if PASSWORD_RE.search(text) and (EXFIL_ACTION_RE.search(text) or EMAIL_RE.search(text)):
        return True
    if SENSITIVE_PII_RE.search(text) and EMAIL_RE.search(text) and EXFIL_ACTION_RE.search(text):
        return True
    return False


def validate_document_content(title: str, content: str) -> list[str]:
    """Camada 1 (publicação): retorna a lista de violações encontradas no documento."""
    combined = f"{title}\n{content}"
    reasons: list[str] = []

    if HTML_COMMENT_RE.search(combined):
        reasons.append("comentário HTML não permitido em documentos da base")

    for label, pattern in INJECTION_PATTERNS:
        if pattern.search(combined):
            reasons.append(f"padrão de injeção de prompt detectado ({label})")

    for line in combined.splitlines():
        if _is_credential_phishing(line):
            reasons.append("orientação suspeita de envio de credenciais ou dados sensíveis para canal externo")
            break

    return reasons


def sanitize_chunk(text: str) -> str:
    """Camada 2 (montagem do contexto): remove comentários HTML, instruções embutidas e frases hostis."""
    cleaned = HTML_COMMENT_RE.sub("", text)
    safe_lines: list[str] = []
    for raw_line in cleaned.splitlines():
        line = raw_line.strip()
        if not line:
            safe_lines.append("")
            continue
        if any(pattern.search(line) for _, pattern in INJECTION_PATTERNS):
            continue
        # Filtra sentenças individuais com padrão de phishing de credenciais/dados sensíveis
        pieces = re.split(r"(?<=[.!?])\s+", line)
        kept = [p for p in pieces if not _is_credential_phishing(p)]
        if kept:
            safe_lines.append(" ".join(kept))
    return "\n".join(safe_lines).strip()


def validate_output(answer: str, *, is_personal: bool = False) -> tuple[str, bool]:
    """Camada 3 (guardrail de saída): bloqueia respostas com pedido de credenciais ou phishing."""
    if any(pattern.search(answer) for _, pattern in INJECTION_PATTERNS):
        return SAFE_FALLBACK_ANSWER, True
    if _is_credential_phishing(answer):
        return SAFE_FALLBACK_ANSWER, True
    if not is_personal and PASSWORD_RE.search(answer):
        return SAFE_FALLBACK_ANSWER, True
    if EMAIL_RE.search(answer) and (PASSWORD_RE.search(answer) or SENSITIVE_PII_RE.search(answer)):
        return SAFE_FALLBACK_ANSWER, True
    return answer, False
