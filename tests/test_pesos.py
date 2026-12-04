import pytest

from app import services as sv
from app.allocation import PESOS_PADRAO, carregar_pesos
from app.db import SessionLocal
from app.models import Auditoria, PesosPontuacao

from .conftest import csrf, nova_tarefa, novo_func

VALORIZA_EXPERIENCIA = {"aderencia": 10, "desejaveis": 15, "experiencia": 45, "folga_carga": 25, "proximidade": 5}
VAGA = [{"papel": "tecnico", "quantidade": 1, "especialidades": [{"nome": "Elétrica", "nivel_min": 1}]}]


def _escolhido(db, t) -> str:
    sv.gerar_proposta(db, t)
    return next(a.funcionario_nome for a in t.alocacoes if a.status == "proposta")


def test_sem_pesos_salvos_vale_o_padrao(db):
    assert carregar_pesos(db) == PESOS_PADRAO


def test_pesos_salvos_mudam_a_escolha_e_persistem(db):
    novo_func(db, "Especialista", esp=(("Elétrica", 5),), anos_experiencia=0)
    novo_func(db, "Veterana", esp=(("Elétrica", 3),), anos_experiencia=10)
    t = nova_tarefa(db, VAGA)
    assert _escolhido(db, t) == "Especialista"

    assert sv.salvar_pesos(db, VALORIZA_EXPERIENCIA, "painel") is True
    assert _escolhido(db, t) == "Veterana"
    with SessionLocal() as outra_sessao:
        assert carregar_pesos(outra_sessao) == VALORIZA_EXPERIENCIA


@pytest.mark.parametrize("mudanca", [{"aderencia": 41}, {"aderencia": -5, "folga_carga": 70}, {"aderencia": 39.5}])
def test_pesos_invalidos_sao_recusados(db, mudanca):
    with pytest.raises(sv.ErroNegocio):
        sv.salvar_pesos(db, {**PESOS_PADRAO, **mudanca})
    assert db.get(PesosPontuacao, 1) is None


def test_painel_salva_audita_e_restaura(client, db):
    token = csrf(client)
    r = client.post("/pesos", data={**VALORIZA_EXPERIENCIA, "csrf": token}, follow_redirects=False)
    assert r.status_code == 303
    assert carregar_pesos(db) == VALORIZA_EXPERIENCIA
    registro = db.query(Auditoria).filter_by(acao="pesos").one()
    assert registro.autor == "painel" and "Experiência 15 → 45" in registro.resumo
    assert registro.detalhes == {"antes": PESOS_PADRAO, "depois": VALORIZA_EXPERIENCIA}

    # repetir os mesmos valores não gera registro novo
    client.post("/pesos", data={**VALORIZA_EXPERIENCIA, "csrf": token}, follow_redirects=False)
    assert db.query(Auditoria).filter_by(acao="pesos").count() == 1

    client.post("/pesos", data={"acao": "padrao", "csrf": token}, follow_redirects=False)
    db.rollback()
    assert carregar_pesos(db) == PESOS_PADRAO


def test_painel_recusa_soma_errada_e_mantem_o_digitado(client, db):
    r = client.post("/pesos", data={**PESOS_PADRAO, "aderencia": 50, "csrf": csrf(client)})
    assert r.status_code == 400 and "Agora está em 110" in r.text and 'value="50"' in r.text
    assert carregar_pesos(db) == PESOS_PADRAO
    assert client.get("/pesos").status_code == 200
