from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from .config import DATABASE_URL

# pool_pre_ping: reconecta sozinho depois que o Postgres reinicia
engine = create_engine(DATABASE_URL, pool_pre_ping=True)

SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


@event.listens_for(Base.metadata, "before_create")
def _pgvector(_metadata, conn, **_kw) -> None:
    """Os trechos dos contratos guardam vetores: o Postgres precisa da extensão pgvector."""
    conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# Ajustes para bancos criados por versões anteriores (create_all só cria o que não existe).
_AJUSTES = [
    "CREATE INDEX IF NOT EXISTS ix_funcionarios_telegram_id ON funcionarios (telegram_id)",
]


def init_db() -> None:
    from . import models  # noqa: F401  (registra as tabelas)

    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        for sql in _AJUSTES:
            conn.execute(text(sql))
