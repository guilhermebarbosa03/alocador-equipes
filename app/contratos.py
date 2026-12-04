"""Contratos: divisão do texto em trechos (para a busca semântica) e extração de exigências.

A busca fica em `rag.py`: cada trecho vira um vetor (bge-m3) guardado no pgvector. A extração usa o
modelo de IA (LLM_PROVIDER) uma vez, no cadastro, e o gestor revisa antes de salvar.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from pydantic import BaseModel, Field

# ~300 tokens: cabe uma cláusula curta inteira; a longa vira mais de um trecho, e a resposta cita só a parte certa
TAMANHO_TRECHO = 1200
SOBREPOSICAO = 200  # fim de uma parte repetido no começo da seguinte, quando a mesma cláusula é cortada
_TITULO_MAX = 160

# Começo de cláusula (abre um assunto novo): "CLÁUSULA 5", "Capítulo II", "IV –", "3. Prazos"
_CABECALHO = re.compile(
    r"^(cl[aá]usula\b|cap[ií]tulo\b|se[cç][aã]o\b|t[ií]tulo\b|anexo\b|[ivxlc]+\s*[.)\-–—]\s|\d+\s*[.)\-–—]\s)",
    re.IGNORECASE,
)
# Item dentro da cláusula: "5.1", "5.1.2.", "a)", "§ 1º", "Parágrafo único"
_ITEM = re.compile(r"^(\d+(\.\d+)+\.?[)\-–—]?\s|[a-z]\)\s|§|par[aá]grafo\b)", re.IGNORECASE)
_FIM_FRASE = re.compile(r"(?<=[.;:!?])\s+(?=[\"“(]?[A-ZÀ-Ý0-9])")


@dataclass(frozen=True)
class Trecho:
    """Parte de um contrato. `titulo` é o cabeçalho da cláusula a que pertence (None antes da primeira)."""

    ordem: int
    titulo: str | None
    texto: str

    @property
    def completo(self) -> str:
        """O que vira vetor e o que o bot cita: o trecho com o cabeçalho da cláusula na frente."""
        if self.titulo and not self.texto.startswith(self.titulo.rstrip("…")):
            return f"{self.titulo} — {self.texto}"
        return self.texto


def _paragrafos(texto: str) -> list[tuple[str, str]]:
    """(primeira linha, parágrafo). Quebra em linha vazia, em começo de cláusula e em começo de item."""
    blocos: list[list[str]] = []
    atual: list[str] = []
    for linha in texto.splitlines():
        limpa = re.sub(r"\s+", " ", linha).strip()
        if not limpa or _CABECALHO.match(limpa) or _ITEM.match(limpa):
            if atual:
                blocos.append(atual)
            atual = [limpa] if limpa else []
        else:
            atual.append(limpa)
    if atual:
        blocos.append(atual)
    return [(b[0], " ".join(b)) for b in blocos]


def _titulo(linha: str) -> str:
    if len(linha) <= _TITULO_MAX:
        return linha
    return linha[:_TITULO_MAX].rsplit(" ", 1)[0] + "…"


def _frases(paragrafo: str) -> list[str]:
    frases = []
    for f in _FIM_FRASE.split(paragrafo):
        while len(f) > TAMANHO_TRECHO:  # frase enorme (lista sem ponto final): corta entre palavras
            corte = f.rfind(" ", 0, TAMANHO_TRECHO)
            corte = corte if corte > TAMANHO_TRECHO // 2 else TAMANHO_TRECHO
            frases.append(f[:corte].strip())
            f = f[corte:].strip()
        if f:
            frases.append(f)
    return frases


def _quebrar(paragrafo: str) -> list[str]:
    """Parágrafo longo: partes de até TAMANHO_TRECHO, cortadas em fim de frase, com sobreposição."""
    if len(paragrafo) <= TAMANHO_TRECHO:
        return [paragrafo]
    frases = _frases(paragrafo)
    partes: list[str] = []
    inicio = 0
    while inicio < len(frases):
        fim, tamanho = inicio, 0
        while fim < len(frases) and (fim == inicio or tamanho + 1 + len(frases[fim]) <= TAMANHO_TRECHO):
            tamanho += len(frases[fim]) + (fim > inicio)
            fim += 1
        partes.append(" ".join(frases[inicio:fim]))
        if fim >= len(frases):
            break
        # a próxima parte começa repetindo as últimas frases desta, até SOBREPOSICAO caracteres
        volta, repetido = fim, 0
        while volta - 1 > inicio and repetido + len(frases[volta - 1]) <= SOBREPOSICAO:
            volta -= 1
            repetido += len(frases[volta]) + 1
        inicio = volta
    return partes


def dividir(texto: str | None) -> list[Trecho]:
    """Divide o contrato em trechos que seguem a estrutura dele.

    Cada cláusula é um assunto: os itens dela (5.1, a), § 1º) ficam juntos enquanto couberem em
    TAMANHO_TRECHO e levam o cabeçalho da cláusula. Cláusula longa vira várias partes, cortadas em fim
    de frase e com um pouco de sobreposição. Duas cláusulas nunca ficam no mesmo trecho.
    """
    if not texto or not texto.strip():
        return []
    secoes: list[tuple[str | None, list[str]]] = [(None, [])]
    for primeira, paragrafo in _paragrafos(texto):
        if _CABECALHO.match(primeira):
            secoes.append((_titulo(primeira), []))
        secoes[-1][1].append(paragrafo)
    trechos: list[Trecho] = []
    for titulo, paragrafos in secoes:
        atual = ""
        for parte in (p for paragrafo in paragrafos for p in _quebrar(paragrafo)):
            if atual and len(atual) + 1 + len(parte) > TAMANHO_TRECHO:
                trechos.append(Trecho(len(trechos), titulo, atual))
                atual = parte
            else:
                atual = f"{atual} {parte}".strip()
        if atual:
            trechos.append(Trecho(len(trechos), titulo, atual))
    return trechos


class RegrasContrato(BaseModel):
    """Exigências obrigatórias para a equipe que executa serviços deste contrato."""

    cliente: str | None = Field(None, description="Nome do cliente/contratante, se aparecer")
    certificacoes: list[str] = Field(
        default_factory=list, description='Certificações/NRs obrigatórias para quem executa, ex.: ["NR10", "NR35"]'
    )
    anos_experiencia_min: float = Field(0, description="Experiência mínima exigida da equipe, em anos (0 se não disser)")
    exige_tecnico_seguranca: bool = Field(False, description="Se exige técnico de segurança do trabalho no local")
    observacoes: str | None = Field(None, description="Outras exigências relevantes para a equipe, em uma ou duas frases")


def extrair_regras(texto: str, modelo=None) -> RegrasContrato:
    """Lê o contrato com o modelo de IA e devolve as exigências estruturadas. `modelo` permite testar sem a API."""
    if modelo is None:
        from . import provedores

        modelo = provedores.criar_modelo(timeout=90).with_structured_output(RegrasContrato)
    prompt = (
        "Extraia do contrato abaixo SOMENTE exigências obrigatórias para a equipe que executa o serviço. "
        "Não invente: se o texto não disser, deixe vazio.\n\n" + texto[:60000]
    )
    resultado = modelo.invoke(prompt)
    return resultado if isinstance(resultado, RegrasContrato) else RegrasContrato.model_validate(resultado)
