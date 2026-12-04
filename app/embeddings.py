"""Modelo de embeddings das cláusulas: BAAI/bge-m3, rodando neste computador (ONNX, sem PyTorch).

É fixo e não depende de LLM_PROVIDER: trocar o provedor do agente não muda os vetores já guardados.
O bge-m3 é multilíngue (bom em português), gera vetores de 1024 dimensões e aceita textos longos.

Não importa `config` de propósito: o Dockerfile roda `python -m app.embeddings` no build para deixar
o modelo dentro da imagem, quando ainda não há .env nem banco.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from typing import Iterable, Protocol

log = logging.getLogger(__name__)

MODELO = "BAAI/bge-m3"
DIMENSOES = 1024
# Onde o modelo (~2,2 GB) fica guardado. No Docker vem pronto na imagem, em /srv/modelos.
PASTA = os.getenv("MODELOS_DIR") or ".modelos"
_ESPERA_APOS_FALHA = 600  # segundos sem tentar carregar de novo depois de uma falha (sem rede, sem disco...)


class Modelo(Protocol):
    def embed(self, documentos: Iterable[str], **kw) -> Iterable: ...


_modelo: Modelo | None = None
_falha: tuple[float, str] | None = None
_trava = threading.Lock()


class ModeloIndisponivel(RuntimeError):
    pass


def _registrar() -> None:
    """O bge-m3 denso não vem na lista do fastembed: registra o ONNX oficial do repositório da BAAI."""
    from fastembed import TextEmbedding
    from fastembed.common.model_description import ModelSource, PoolingType

    if any(m["model"] == MODELO for m in TextEmbedding.list_supported_models()):
        return
    TextEmbedding.add_custom_model(
        model=MODELO, pooling=PoolingType.CLS, normalization=True, sources=ModelSource(hf=MODELO),
        dim=DIMENSOES, model_file="onnx/model.onnx", additional_files=["onnx/model.onnx_data"],
        description="bge-m3 (vetor denso)", license="mit", size_in_gb=2.27,
    )


def carregar() -> Modelo:
    """Carrega o modelo uma vez por processo (baixa na primeira vez, se não estiver na pasta)."""
    global _modelo, _falha
    if _modelo is not None:
        return _modelo
    with _trava:
        if _modelo is not None:
            return _modelo
        if _falha and time.monotonic() - _falha[0] < _ESPERA_APOS_FALHA:
            raise ModeloIndisponivel(_falha[1])
        try:
            from fastembed import TextEmbedding

            _registrar()
            inicio = time.monotonic()
            _modelo = TextEmbedding(MODELO, cache_dir=PASTA)
            log.info("Modelo de embeddings %s carregado em %.1fs", MODELO, time.monotonic() - inicio)
        except Exception as e:
            _falha = (time.monotonic(), f"modelo de embeddings {MODELO} indisponível: {type(e).__name__}: {e}")
            log.warning(_falha[1])
            raise ModeloIndisponivel(_falha[1]) from e
        _falha = None
        return _modelo


def definir(modelo: Modelo | None) -> None:
    """Troca o modelo (testes usam um modelo falso, sem baixar nada). None volta ao bge-m3."""
    global _modelo, _falha
    _modelo, _falha = modelo, None


def vetores(textos: list[str]) -> list[list[float]]:
    """Um vetor normalizado por texto, na mesma ordem."""
    if not textos:
        return []
    return [[float(x) for x in v] for v in carregar().embed(textos, batch_size=8)]


def vetor(texto: str) -> list[float]:
    return vetores([texto])[0]


if __name__ == "__main__":  # baixa o modelo e confere que roda: python -m app.embeddings
    logging.basicConfig(level=logging.INFO)
    v = vetor("Cláusula de segurança: uso obrigatório de EPI.")
    print(f"{MODELO} pronto em {os.path.abspath(PASTA)} ({len(v)} dimensões)")
