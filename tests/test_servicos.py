"""Serviços novos: edição/remarcação, avisos para a equipe, pedidos de ausência, vencimentos, semana, contratos."""

from datetime import date, datetime

import pytest
from sqlalchemy import func, select

from app import contratos, embeddings, rag, schemas
from app import services as sv
from app.models import Auditoria, Notificacao, TrechoContrato

from .conftest import em, nova_tarefa, novo_func

TEC = {"papel": "tecnico", "quantidade": 1}


def avisos(db):
    db.expire_all()
    return [(n.funcionario.nome, n.tipo) for n in db.scalars(select(Notificacao).order_by(Notificacao.id))]


def dados_tarefa(t, **kw):
    base = {"titulo": t.titulo, "inicio": t.inicio, "fim": t.fim, "tipo": t.tipo, "local": t.local,
            "prioridade": t.prioridade, "contrato": t.contrato,
            "requisitos": [{"id": r.id, "papel": r.papel, "quantidade": r.quantidade} for r in t.requisitos]}
    return schemas.TarefaIn(**{**base, **kw})


def test_remarcar_revalida_e_nao_tira_ninguem_sozinho(db):
    ana = novo_func(db, "Ana", telegram_id="111")
    t = nova_tarefa(db, [TEC])
    sv.gerar_proposta(db, t)
    sv.confirmar(db, t)
    sv.criar_indisponibilidade(db, ana, schemas.IndisponibilidadeIn(inicio=em(3, 0), fim=em(4, 0), motivo="folga"))

    assert [a.funcionario_nome for a, _ in sv.simular_remarcacao(db, t, em(3, 8), em(3, 17))] == ["Ana"]
    problemas = sv.remarcar_tarefa(db, t, em(3, 8), em(3, 17), "teste")
    assert [(a.funcionario_nome, m[0][:11]) for a, m in problemas] == [("Ana", "indisponíve")]
    assert t.status == "alocada"  # continua confirmada; o gestor decide
    assert avisos(db) == [("Ana", "alocado"), ("Ana", "remarcado")]


def test_editar_tarefa_descarta_propostas_e_protege_vaga_confirmada(db):
    ana = novo_func(db, "Ana")
    novo_func(db, "Beto")
    t = nova_tarefa(db, [{**TEC, "quantidade": 2}])
    rid = t.requisitos[0].id
    sv.confirmar(db, t, [schemas.Escolha(requisito_id=rid, funcionario_id=ana.id)])
    sv.gerar_proposta(db, t)
    assert any(a.status == "proposta" for a in t.alocacoes)

    with pytest.raises(sv.ErroNegocio, match="remover a vaga"):  # a vaga da Ana sumiria
        sv.editar_tarefa(db, t, dados_tarefa(t, requisitos=[{"papel": "tecnico"}]))
    db.rollback()
    t = sv.obter_tarefa(db, t.id)
    with pytest.raises(sv.ErroNegocio, match="tem gente confirmada"):  # trocar a função de vaga ocupada
        sv.editar_tarefa(db, t, dados_tarefa(t, requisitos=[{"id": rid, "papel": "engenheiro", "quantidade": 2}]))
    db.rollback()
    t = sv.obter_tarefa(db, t.id)
    sv.editar_tarefa(db, t, dados_tarefa(t, titulo="Nova", requisitos=[
        {"id": rid, "papel": "tecnico", "quantidade": 2}, {"papel": "engenheiro", "quantidade": 1}]))
    assert t.titulo == "Nova" and [r.papel for r in t.requisitos] == ["tecnico", "engenheiro"]
    assert not any(a.status == "proposta" for a in t.alocacoes) and t.status == "parcial"


def test_avisos_so_para_quem_tem_telegram(db):
    ana = novo_func(db, "Ana", telegram_id="111")
    novo_func(db, "Beto")
    t = nova_tarefa(db, [{**TEC, "quantidade": 2}])
    sv.gerar_proposta(db, t)
    sv.confirmar(db, t)
    assert avisos(db) == [("Ana", "alocado")]

    aloc = next(a for a in t.alocacoes if a.funcionario_id == ana.id)
    sv.cancelar_alocacao(db, aloc, "teste")
    assert avisos(db)[-1] == ("Ana", "removido")
    assert db.scalar(select(Auditoria).where(Auditoria.acao == "cancelar_alocacao")).autor == "teste"


def test_resposta_ao_aviso(db):
    novo_func(db, "Ana", telegram_id="111")
    t = nova_tarefa(db, [TEC])
    sv.gerar_proposta(db, t)
    [aloc] = sv.confirmar(db, t)
    [n] = sv.notificacoes_pendentes(db)
    with pytest.raises(sv.ErroNegocio):  # só a própria pessoa responde
        sv.responder_notificacao(db, n.id, "999", "imprevisto")
    n, ainda_vale = sv.responder_notificacao(db, n.id, "111", "imprevisto")
    assert n.resposta == "imprevisto" and ainda_vale.id == aloc.id
    with pytest.raises(sv.ErroNegocio):
        sv.responder_notificacao(db, n.id, "111", "ciente")


def test_avisos_velhos_ou_de_tarefa_passada_expiram(db, monkeypatch):
    novo_func(db, "Ana", telegram_id="111")
    t = nova_tarefa(db, [TEC])
    sv.gerar_proposta(db, t)
    sv.confirmar(db, t)
    monkeypatch.setattr(sv, "agora", lambda: datetime(2026, 11, 20))
    assert sv.notificacoes_pendentes(db) == []
    assert db.scalar(select(Notificacao)).situacao == "expirada"


def test_pedido_de_ausencia_aprovado_vira_indisponibilidade(db):
    ana = novo_func(db, "Ana")
    t = nova_tarefa(db, [TEC])
    sv.gerar_proposta(db, t)
    sv.confirmar(db, t)
    s = sv.criar_solicitacao(db, ana, em(1, 0), em(2, 0), "atestado")
    assert [x.id for x in sv.solicitacoes(db)] == [s.id]
    afetadas = sv.decidir_solicitacao(db, s, True, "gestor")
    assert [a.tarefa_id for a in afetadas] == [t.id] and s.status == "aprovada"
    assert len(ana.indisponibilidades) == 1
    with pytest.raises(sv.ErroNegocio):
        sv.decidir_solicitacao(db, s, False, "gestor")


def test_vencimentos_ignora_a_vencida_que_foi_renovada(db):
    novo_func(db, "Renovou", cert=(("NR10", date(2026, 10, 1)), ("NR10", date(2027, 10, 1))))
    novo_func(db, "Vencida", cert=(("NR10", date(2026, 10, 1)),))
    novo_func(db, "Vence", cert=(("NR35", date(2026, 12, 1)),))
    novo_func(db, "Inativo", cert=(("NR35", date(2026, 11, 20)),), ativo=False)
    itens = sv.vencimentos(db, 30)
    assert [(v["nome"], v["dias"]) for v in itens] == [("Vencida", -45), ("Vence", 16)]
    assert "venceu em 01/10/2026" in sv.texto_vencimentos(itens)


def test_grade_da_semana(db):
    novo_func(db, "Ana", carga_horaria_semanal=40)
    t = nova_tarefa(db, [TEC], inicio=em(0, 8), fim=em(1, 17), tipo="campo")
    sv.gerar_proposta(db, t)
    sv.confirmar(db, t)
    [linha] = sv.grade_semana(db, em(0, 0).date())["linhas"]
    assert linha["horas"][:3] == [8.0, 8.0, 0.0] and linha["total"] == 16 and linha["pct"] == 40
    assert linha["celulas"][0][0]["campo"] and linha["celulas"][2] == []


def test_resumo_semanal_uma_vez_por_semana(db, monkeypatch):
    monkeypatch.setattr(sv, "agora", lambda: datetime(2026, 11, 16, 7, 0))  # segunda, antes das 8h
    assert not sv.resumo_semanal_devido(db)
    monkeypatch.setattr(sv, "agora", lambda: datetime(2026, 11, 16, 9, 0))
    assert sv.resumo_semanal_devido(db)
    sv.marcar_resumo_semanal(db, "Resumo")
    monkeypatch.setattr(sv, "agora", lambda: datetime(2026, 11, 18, 9, 0))  # quarta da mesma semana
    assert not sv.resumo_semanal_devido(db)
    monkeypatch.setattr(sv, "agora", lambda: datetime(2026, 11, 23, 8, 30))  # segunda seguinte
    assert sv.resumo_semanal_devido(db)


CONTRATO = (
    "CONTRATO DE PRESTAÇÃO DE SERVIÇOS\nEnergia Norte S.A. e a CONTRATADA.\n\n"
    "CLÁUSULA 1 – OBJETO\nManutenção preventiva e corretiva das subestações.\n\n"
    "CLÁUSULA 5 – SEGURANÇA\n5.1 É obrigatório o uso de EPI: capacete e luvas isolantes.\n"
    "5.2 Toda a equipe deve ter NR10 válida.\n\n"
    "CLÁUSULA 8 – PENALIDADES\nAtraso no atendimento gera multa de 2% do valor mensal."
)


def test_divisao_segue_as_clausulas():
    trechos = contratos.dividir(CONTRATO)
    assert [t.titulo for t in trechos] == [
        None, "CLÁUSULA 1 – OBJETO", "CLÁUSULA 5 – SEGURANÇA", "CLÁUSULA 8 – PENALIDADES"]
    seguranca = trechos[2]
    assert "5.1" in seguranca.texto and "5.2" in seguranca.texto  # itens ficam com a cláusula
    assert contratos.dividir("") == [] and contratos.dividir(None) == []


def test_clausula_longa_vira_partes_com_sobreposicao():
    frases = [f"Item {i} trata do prazo de atendimento emergencial na subestação {i}." for i in range(80)]
    trechos = contratos.dividir("CLÁUSULA 9 – PRAZOS\n" + " ".join(frases))
    assert len(trechos) > 3
    assert all(len(t.texto) <= contratos.TAMANHO_TRECHO for t in trechos)
    assert all(t.titulo == "CLÁUSULA 9 – PRAZOS" for t in trechos)
    assert all(t.completo.startswith("CLÁUSULA 9 – PRAZOS") for t in trechos)  # a parte do meio leva o cabeçalho
    for anterior, seguinte in zip(trechos, trechos[1:]):
        assert seguinte.texto.split(". ")[0] in anterior.texto  # começa repetindo o fim da anterior
    juntos = " ".join(t.texto for t in trechos)
    assert all(f in juntos for f in frases)  # nada se perde


def test_busca_de_clausulas_indexa_e_reindexa(db):
    c = sv.salvar_contrato(db, schemas.ContratoIn(codigo="CT-1", texto=CONTRATO))
    assert not rag.atualizado(db, c)
    [trecho] = rag.buscar(db, c, "qual a multa por atraso?", k=1)
    assert trecho.startswith("CLÁUSULA 8 – PENALIDADES") and "multa de 2%" in trecho
    assert rag.atualizado(db, c)
    assert db.scalar(select(func.count()).select_from(TrechoContrato)) == 4

    dados = schemas.ContratoIn(codigo="CT-1", texto=CONTRATO.replace("2%", "5%"))
    sv.salvar_contrato(db, dados, c)
    assert not rag.atualizado(db, c)
    assert rag.indexar_pendentes() == ["CT-1"]
    assert "multa de 5%" in rag.buscar(db, c, "multa por atraso", k=1)[0]
    assert rag.indexar_pendentes() == []

    sv.remover_contrato(db, c)
    assert db.scalar(select(func.count()).select_from(TrechoContrato)) == 0


def test_busca_sem_texto_ou_sem_modelo(db, monkeypatch):
    vazio = sv.salvar_contrato(db, schemas.ContratoIn(codigo="CT-2"))
    assert rag.buscar(db, vazio, "multa") == [] and rag.atualizado(db, vazio)
    c = sv.salvar_contrato(db, schemas.ContratoIn(codigo="CT-3", texto=CONTRATO))

    def sem_modelo():
        raise embeddings.ModeloIndisponivel("sem rede")

    monkeypatch.setattr(embeddings, "carregar", sem_modelo)
    with pytest.raises(embeddings.ModeloIndisponivel):
        rag.buscar(db, c, "multa")


@pytest.mark.modelo_real
def test_busca_semantica_com_bge_m3(db):
    try:
        embeddings.carregar()
    except embeddings.ModeloIndisponivel:
        pytest.skip("bge-m3 não baixado (python -m app.embeddings)")
    c = sv.salvar_contrato(db, schemas.ContratoIn(codigo="CT-1", texto=CONTRATO))
    # sem nenhuma palavra em comum com a cláusula: só a busca semântica acha
    assert "capacete" in rag.buscar(db, c, "precisa de equipamento de proteção na cabeça?", k=1)[0]
    assert "multa de 2%" in rag.buscar(db, c, "quanto pagamos se chegarmos tarde?", k=1)[0]
    assert rag.buscar(db, c, "qual a receita de bolo de cenoura?") == []


def test_extrair_regras_com_modelo_falso():
    class Falso:
        def invoke(self, prompt):
            assert "NR35" in prompt
            return {"certificacoes": ["NR35"], "anos_experiencia_min": 2, "exige_tecnico_seguranca": True}

    regras = contratos.extrair_regras("A equipe deve ter NR35.", modelo=Falso())
    assert regras.certificacoes == ["NR35"] and regras.exige_tecnico_seguranca
