import os

from dotenv import load_dotenv
from sqlalchemy import URL, create_engine, text
from sqlalchemy.exc import OperationalError

load_dotenv()

# antes de importar o app: banco só de testes e nada vindo do .env local que mude o comportamento
BANCO_TESTE = "alocacao_teste"
URL_TESTE = URL.create(
    "postgresql+psycopg",
    username=os.getenv("POSTGRES_USER") or "alocacao",
    password=os.getenv("POSTGRES_PASSWORD"),
    host=os.getenv("POSTGRES_HOST") or "localhost",
    port=int(os.getenv("POSTGRES_PORT") or 5433),
    database=BANCO_TESTE,
)
os.environ["DATABASE_URL"] = URL_TESTE.render_as_string(hide_password=False)
os.environ["SECRET_KEY"] = "chave-de-teste"
os.environ["PAINEL_SENHA"] = ""
os.environ["API_TOKEN"] = ""
os.environ["APP_TIMEZONE"] = "America/Sao_Paulo"
os.environ["LLM_PROVIDER"] = "gemini"  # mensagens de erro e voz não dependem do provedor do .env local

from datetime import datetime, timedelta  # noqa: E402

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import embeddings, rag  # noqa: E402
from app import models  # noqa: E402,F401
from app import schemas  # noqa: E402
from app import services as sv  # noqa: E402
from app.db import Base, SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.texto import norm  # noqa: E402

SEG = datetime(2026, 11, 16)  # uma segunda-feira


def em(dias: int, hora: int, minuto: int = 0) -> datetime:
    return SEG + timedelta(days=dias, hours=hora, minutes=minuto)


@pytest.fixture(scope="session", autouse=True)
def _banco_de_teste():
    """Cria o banco de testes, separado do banco de desenvolvimento, e recria as tabelas."""
    admin = create_engine(URL_TESTE.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            if not conn.scalar(text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": BANCO_TESTE}):
                conn.execute(text(f'CREATE DATABASE "{BANCO_TESTE}"'))
    except OperationalError as e:
        pytest.exit(f"Postgres indisponível. Suba com: docker compose up -d db\n{e}", returncode=2)
    finally:
        admin.dispose()
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    yield
    engine.dispose()


@pytest.fixture(autouse=True)
def _banco_limpo(_banco_de_teste):
    tabelas = ", ".join(f'"{t.name}"' for t in Base.metadata.sorted_tables)
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL lock_timeout = '5s'"))  # sessão esquecida aberta falha em vez de travar
        conn.execute(text(f"TRUNCATE {tabelas} RESTART IDENTITY CASCADE"))
    yield


@pytest.fixture(autouse=True)
def _agora_fixo(monkeypatch):
    """O "agora" dos serviços fica no domingo antes da semana dos testes (avisos não expiram)."""
    fixo = lambda: datetime(2026, 11, 15, 10, 0)  # noqa: E731
    monkeypatch.setattr(sv, "agora", fixo)
    monkeypatch.setattr(sv, "hoje", lambda: fixo().date())


def pytest_configure(config):
    config.addinivalue_line("markers", "modelo_real: usa o bge-m3 de verdade (pula se não estiver baixado)")


class EmbeddingsFalsos:
    """Vetor por palavras (5 primeiras letras, sem acento): parecido o bastante para testar sem baixar o bge-m3."""

    def embed(self, textos, **_kw):
        import hashlib
        import math
        import re

        for t in textos:
            v = [0.0] * embeddings.DIMENSOES
            v[0] = 0.05  # nunca um vetor nulo (cosseno indefinido)
            for palavra in re.findall(r"[a-z0-9]{3,}", norm(t)):
                v[1 + int(hashlib.md5(palavra[:5].encode()).hexdigest(), 16) % (len(v) - 1)] += 1
            n = math.sqrt(sum(x * x for x in v))
            yield [x / n for x in v]


@pytest.fixture(autouse=True)
def _embeddings(request, monkeypatch):
    if request.node.get_closest_marker("modelo_real"):
        embeddings.definir(None)
    else:
        embeddings.definir(EmbeddingsFalsos())
        monkeypatch.setattr(rag, "SIMILARIDADE_MIN", 0.2)
        monkeypatch.setattr(rag, "MARGEM", 0.2)
    yield
    embeddings.definir(None)


@pytest.fixture
def db():
    s = SessionLocal()
    yield s
    s.close()


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def csrf(client) -> str:
    """Token do formulário: o painel põe no cookie `csrf` na primeira visita."""
    if not client.cookies.get("csrf"):
        client.get("/saude")
        client.get("/login")
    return client.cookies.get("csrf")


def novo_func(db, nome, papel="tecnico", esp=(("Elétrica", 4),), cert=(("NR10", None),), **kw):
    return sv.criar_funcionario(db, schemas.FuncionarioIn(
        nome=nome, papel=papel,
        especialidades=[{"nome": n, "nivel": nv} for n, nv in esp],
        certificacoes=[{"nome": n, "validade": v} for n, v in cert],
        **kw,
    ))


def nova_tarefa(db, requisitos, inicio=None, fim=None, **kw):
    return sv.criar_tarefa(db, schemas.TarefaIn(
        titulo=kw.pop("titulo", "Tarefa"), inicio=inicio or em(1, 8), fim=fim or em(1, 17),
        requisitos=requisitos, **kw,
    ))
