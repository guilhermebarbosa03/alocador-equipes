"""Busca semântica nas cláusulas dos contratos (RAG).

1. `contratos.dividir` corta o texto do contrato em trechos que seguem as cláusulas.
2. `embeddings` transforma cada trecho em um vetor (bge-m3, local, o mesmo para qualquer LLM_PROVIDER).
3. Os vetores ficam no Postgres, na tabela contrato_trechos (pgvector), ao lado do resto dos dados.
4. A pergunta vira vetor, e os trechos mais próximos (distância de cosseno) são citados pelo agente.

O painel só grava o texto. Quem indexa é o bot: no ciclo de fundo e, se ainda faltar, na hora da pergunta.
Assim só o bot carrega o modelo na memória.
"""

from __future__ import annotations

import hashlib
import logging

from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from . import embeddings
from .contratos import Trecho, dividir
from .db import SessionLocal
from .models import Contrato, TrechoContrato

log = logging.getLogger(__name__)

# Similaridade de cosseno mínima para citar um trecho. Medido com o bge-m3 num contrato de exemplo:
# a cláusula certa fica entre 0,57 e 0,68, e as outras (ou pergunta fora do contrato) até 0,42.
SIMILARIDADE_MIN = 0.45
# Além do melhor trecho, só cita os que ficam perto dele (evita completar a resposta com trecho fraco).
MARGEM = 0.12


def versao(texto: str | None) -> str:
    """Identifica o índice: muda quando o texto ou o modelo muda."""
    return hashlib.sha256(f"{embeddings.MODELO}\n{texto or ''}".encode()).hexdigest()


def _versoes(db: Session, contrato_id: int) -> set[str]:
    return set(db.scalars(select(TrechoContrato.versao).where(TrechoContrato.contrato_id == contrato_id).distinct()))


def atualizado(db: Session, c: Contrato) -> bool:
    """O índice corresponde ao texto atual? Contrato sem texto está em dia quando não tem trechos."""
    existentes = _versoes(db, c.id)
    if not (c.texto or "").strip():
        return not existentes
    return existentes == {versao(c.texto)}


def indexar(contrato_id: int) -> int:
    """Refaz os trechos e vetores de um contrato. Devolve quantos trechos ficaram."""
    with SessionLocal() as db:
        # um processo por vez por contrato: o ciclo do bot e uma pergunta podem chegar juntos
        db.execute(text("SELECT pg_advisory_xact_lock(:a, :b)"), {"a": 7317, "b": contrato_id})
        c = db.get(Contrato, contrato_id)
        if c is None:
            return 0
        if atualizado(db, c):
            return db.scalar(select(func.count()).select_from(TrechoContrato).where(TrechoContrato.contrato_id == c.id)) or 0
        trechos = dividir(c.texto)
        vetores = embeddings.vetores([t.completo for t in trechos])
        v = versao(c.texto)
        db.execute(delete(TrechoContrato).where(TrechoContrato.contrato_id == c.id))
        db.add_all(
            TrechoContrato(contrato_id=c.id, ordem=t.ordem, titulo=t.titulo, texto=t.texto, versao=v, embedding=e)
            for t, e in zip(trechos, vetores)
        )
        db.commit()
        log.info("Contrato %s indexado: %d trecho(s)", c.codigo, len(trechos))
        return len(trechos)


def indexar_pendentes() -> list[str]:
    """Indexa os contratos com texto novo ou alterado. Devolve os códigos indexados."""
    with SessionLocal() as db:
        pendentes = [(c.id, c.codigo) for c in db.scalars(select(Contrato)) if not atualizado(db, c)]
    feitos = []
    for cid, codigo in pendentes:
        indexar(cid)
        feitos.append(codigo)
    return feitos


def buscar(db: Session, c: Contrato, pergunta: str, k: int = 3) -> list[str]:
    """Os trechos do contrato mais ligados à pergunta, na ordem em que aparecem no contrato.

    Levanta `embeddings.ModeloIndisponivel` se o modelo não carregar.
    """
    if not (c.texto or "").strip() or not pergunta.strip():
        return []
    if not atualizado(db, c):
        indexar(c.id)
    distancia = TrechoContrato.embedding.cosine_distance(embeddings.vetor(pergunta))
    linhas = db.execute(
        select(TrechoContrato, distancia.label("d"))
        .where(TrechoContrato.contrato_id == c.id, TrechoContrato.versao == versao(c.texto))
        .order_by(distancia)
        .limit(k)
    ).all()
    if not linhas:
        return []
    melhor = 1 - linhas[0].d
    escolhidos = [t for t, d in linhas if 1 - d >= SIMILARIDADE_MIN and 1 - d >= melhor - MARGEM]
    return [Trecho(t.ordem, t.titulo, t.texto).completo for t in sorted(escolhidos, key=lambda t: t.ordem)]

