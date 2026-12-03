"""Usuarios SQL Server > Views do ERP: as funcoes puras (sem banco)."""
from datetime import datetime

from app.services import acessos_sql_views as v


def test_servidores_erp_em():
    assert v.servidores_erp_em("SELECT * FROM OPENQUERY(ERP, 'SELECT 1 FROM DUMMY')") == ["ERP"]
    assert v.servidores_erp_em("select * from openquery ( [ERP_QAS] , 'x') a join OPENQUERY(ERP_DEV,'y') b on 1=1") == ["ERP_DEV", "ERP_QAS"]
    assert v.servidores_erp_em("SELECT * FROM [ERP].HANA.ERPHANADB.VBAK") == ["ERP"]
    assert v.servidores_erp_em("SELECT * FROM dbo.TB_ITEM_ERP") == []          # tabela com ERP no nome nao e servidor
    assert v.servidores_erp_em("SELECT * FROM OPENQUERY(QAS, 'x')") == []      # QAS segue aberto, fora
    assert v.servidores_erp_em(None) == []


def test_tabela_de():
    assert v.tabela_de("V_DEPARA_ITENS") == "TB_DEPARA_ITENS"
    assert v.tabela_de("VW_PRODUCAO") == "TB_VW_PRODUCAO"


def test_plano_grants():
    liberar, retirar = v.plano_grants({"ana", "Bia"}, {"bia", "Bia", "carlos"})
    assert liberar == ["bia", "carlos"]
    assert retirar == ["ana"]
    assert v.plano_grants(set(), set()) == ([], [])


def test_montar_bancos_junta_erp_cache_e_grants():
    modulos = [
        {"banco": "ZERP", "esquema": "dbo", "nome": "V_FATURAMENTO", "servidores": ["ERP"]},
        {"banco": "ZERP", "esquema": "dbo", "nome": "V_DEPARA_ITENS_ERP", "servidores": ["ERP"]},  # copia da liberada
        {"banco": "DW", "esquema": "dbo", "nome": "v_ERP_ADR6", "servidores": ["ERP"]},
    ]
    cache = [{"banco": "ZERP", "esquema": "dbo", "view_nome": "V_DEPARA_ITENS", "ativo": True,
              "criado_em": datetime(2026, 11, 13, 15, 0), "ultima_carga": datetime(2026, 11, 13, 16, 0),
              "linhas": 26946, "segundos": 17, "erro": None, "pedido_por": "Fulano", "motivo": "auditoria", "liberada_por": "admin"}]
    grants = [{"banco": "ZERP", "esquema": "dbo", "view_nome": "V_DEPARA_ITENS", "login": "usuario_c"}]
    out = v.montar_bancos(modulos, cache, grants)

    assert [b["banco"] for b in out] == ["DW", "ZERP"]
    zerp = out[1]
    nomes = [x["nome"] for x in zerp["views"]]
    assert nomes == ["V_DEPARA_ITENS", "V_FATURAMENTO"]          # a copia _ERP nao aparece sozinha
    dep = zerp["views"][0]
    assert dep["liberada"] is True and dep["tabela"] == "TB_DEPARA_ITENS" and dep["concedidos"] == ["usuario_c"]
    assert dep["pedido_por"] == "Fulano"
    assert zerp["views"][1]["liberada"] is False and zerp["views"][1]["tabela"] is None
    assert (zerp["total"], zerp["liberadas"], zerp["concedidos"]) == (2, 1, 1)


def test_montar_bancos_copia_erp_sem_cache_aparece():
    # V_X_ERP sem a V_X liberada e uma view qualquer que le o ERP: aparece
    out = v.montar_bancos([{"banco": "ZERP", "esquema": "dbo", "nome": "V_X_ERP", "servidores": ["ERP"]}], [], [])
    assert out[0]["views"][0]["nome"] == "V_X_ERP"


def test_servidores_em_qualquer_servidor_vinculado():
    s = ["ERP", "SRV_RM", r"SRV_EGA\INSTANCIA", "SRV_CHAMADOS"]
    assert v.servidores_em("select * from SRV_RM.CORPORERM.dbo.PFUNC", s) == ["SRV_RM"]
    assert v.servidores_em("select * from [SRV_RM].[CORPORERM].[dbo].[PFUNC]", s) == ["SRV_RM"]
    assert v.servidores_em("select * from CORPORERM.dbo.PFUNC", s) == []                       # 3 partes: banco local
    assert v.servidores_em(r"select * from [SRV_EGA\INSTANCIA].BANCO_PCP.dbo.X", s) == [r"SRV_EGA\INSTANCIA"]
    assert v.servidores_em("select * from OPENQUERY ( SRV_CHAMADOS , 'x')", s) == ["SRV_CHAMADOS"]
    assert v.servidores_em("select a.ERP, b.x from t a", s) == []


def test_linhas_excel_uma_por_login_e_view_liberada_sem_ninguem():
    views = {
        "bancos": [{"banco": "ZERP", "views": [
            {"banco": "ZERP", "esquema": "dbo", "nome": "V_A", "servidores": ["ERP"], "liberada": True, "tabela": "TB_A",
             "ultima_carga": None, "linhas": 10, "erro": None, "liberada_em": None, "liberada_por": "admin", "pedido_por": "Fulano",
             "motivo": "m", "concedidos": ["ana", "bia"]},
            {"banco": "ZERP", "esquema": "dbo", "nome": "V_B", "servidores": ["ERP"], "liberada": True, "tabela": "TB_B",
             "ultima_carga": None, "linhas": 1, "erro": None, "liberada_em": None, "liberada_por": None, "pedido_por": None,
             "motivo": None, "concedidos": []},
            {"banco": "ZERP", "esquema": "dbo", "nome": "V_C", "servidores": ["ERP"], "liberada": False, "tabela": None,
             "ultima_carga": None, "linhas": None, "erro": None, "liberada_em": None, "liberada_por": None, "pedido_por": None,
             "motivo": None, "concedidos": []},
        ]}],
        "liberacoes": [{"banco": "ZERP", "esquema": "dbo", "view_nome": "V_A", "login": "ana", "em": None, "por": "admin",
                        "pedido_por": "Fulano", "motivo": "auditoria"}],
    }
    linhas = v.linhas_excel(views, [{"login": "ana", "pessoa": {"nome": "Ana"}}])
    assert [(l[2], l[3]) for l in linhas] == [("V_A", "ana"), ("V_A", "bia"), ("V_B", None)]   # V_C le direto e sem ninguem: fora
    assert linhas[0][4] == "Ana" and linhas[0][-3] == "admin" and linhas[0][-1] == "auditoria"


def test_listar_devolve_guardado_e_renova_no_fundo(monkeypatch):
    import asyncio
    import time

    chamadas = []

    async def falso():
        chamadas.append(1)
        v._CACHE["em"], v._CACHE["dados"] = time.monotonic(), {"n": len(chamadas)}
        return v._CACHE["dados"]

    monkeypatch.setattr(v, "_ler_do_banco", falso)
    v._CACHE.update({"em": 0.0, "dados": None, "tarefa": None})

    async def roteiro():
        assert (await v.listar())["n"] == 1                 # sem nada guardado: espera a leitura
        assert (await v.listar())["n"] == 1                 # dentro dos 10 min: direto
        v._CACHE["em"] -= v.CACHE_SEGUNDOS + 1               # venceu
        assert (await v.listar())["n"] == 1                 # devolve o velho NA HORA...
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert (await v.listar())["n"] == 2                 # ...e ja renovou por tras
        assert (await v.listar(atualizar=True))["n"] == 3   # Atualizar: le de novo

    asyncio.run(roteiro())
    v._CACHE.update({"em": 0.0, "dados": None, "tarefa": None})


def test_montar_bancos_incompleta_e_liberando():
    # 16/11/2026: no cache (ativo) mas a view ainda le o ERP = a conversao parou no meio
    modulos = [{"banco": "ZERP", "esquema": "dbo", "nome": "V_FATURAMENTO", "servidores": ["ERP"]}]
    cache = [
        {"banco": "ZERP", "esquema": "dbo", "view_nome": "V_FATURAMENTO", "ativo": True},
        {"banco": "ZERP", "esquema": "dbo", "view_nome": "V_DEPARA_ARC", "ativo": True},
    ]
    out = v.montar_bancos(modulos, cache, [], rodando={("ZERP", "dbo", "V_DEPARA_ARC")})
    arc, fat = out[0]["views"]
    assert (fat["liberada"], fat["incompleta"], fat["liberando"]) == (False, True, False)
    assert (arc["liberada"], arc["incompleta"], arc["liberando"]) == (True, False, True)
    assert out[0]["liberadas"] == 1


def test_app_de_e_chave_do_app():
    nome = v.app_de("ZERP", "dbo", "V_FATURAMENTO")
    assert nome == "portal_view|ZERP.dbo.V_FATURAMENTO"
    assert v.chave_do_app(nome) == ("ZERP", "dbo", "V_FATURAMENTO")
    assert v.chave_do_app("Microsoft SQL Server Management Studio") is None
    assert v.chave_do_app(None) is None


def test_texto_do_erro():
    from app.services.acessos_sql import Invalido
    assert v.texto_do_erro(Invalido("View X nao encontrada.")) == "View X nao encontrada."
    assert v.texto_do_erro(RuntimeError("falhou")) == "falhou"


def test_montar_bancos_modo_usuario_ao_vivo():
    # 16/11/2026: liberacao ao vivo -- a original segue lendo o ERP; o GRANT e o nome que o usuario usa sao da V_x_USUARIO
    modulos = [{"banco": "ZERP", "esquema": "dbo", "nome": "V_LIMITE_CREDITO", "servidores": ["ERP"]},
               {"banco": "ZERP", "esquema": "dbo", "nome": "V_OUTRA", "servidores": ["ERP"]}]
    grants = [{"banco": "ZERP", "esquema": "dbo", "view_nome": "V_LIMITE_CREDITO_USUARIO", "login": "usuario_a"},
              {"banco": "ZERP", "esquema": "dbo", "view_nome": "V_LIMITE_CREDITO", "login": "naoconta"}]
    usuario = [{"banco": "ZERP", "esquema": "dbo", "view_nome": "V_LIMITE_CREDITO", "view_usuario": "V_LIMITE_CREDITO_USUARIO"}]
    out = v.montar_bancos(modulos, [], grants, usuario=usuario)
    lim, outra = out[0]["views"]
    assert lim["liberada"] and lim["modo"] == "usuario" and lim["view_usuario"] == "V_LIMITE_CREDITO_USUARIO"
    assert lim["concedidos"] == ["usuario_a"] and lim["tabela"] is None and not lim["incompleta"]
    assert not outra["liberada"] and outra["modo"] is None and outra["view_usuario"] is None
    assert out[0]["liberadas"] == 1


def test_linhas_excel_modo_usuario():
    views = {"liberacoes": [], "bancos": [{"views": [{
        "banco": "ZERP", "esquema": "dbo", "nome": "V_X", "servidores": ["ERP"], "liberada": True, "modo": "usuario",
        "view_usuario": "V_X_USUARIO", "tabela": None, "ultima_carga": None, "linhas": None, "erro": None,
        "liberada_em": None, "liberada_por": None, "pedido_por": None, "motivo": None, "concedidos": ["ana"]}]}]}
    linha = v.linhas_excel(views, [{"login": "ana", "pessoa": {"nome": "Ana"}}])[0]
    assert "ao vivo pela view V_X_USUARIO" in linha


def test_indiretas_view_que_le_o_erp_por_outra_view():
    # 16/11/2026: BancoBI.V_FLUXO le ZERP.dbo.V_FATURAMENTO (que le o ERP) -> tambem precisa aparecer para liberar
    diretas = [{"banco": "ZERP", "esquema": "dbo", "nome": "V_FATURAMENTO", "servidores": ["ERP"]}]
    outras = [
        {"banco": "BancoBI", "esquema": "dbo", "nome": "V_FLUXO", "definicao": "CREATE VIEW V_FLUXO AS SELECT * FROM ZERP.dbo.V_FATURAMENTO f JOIN X ON 1=1"},
        {"banco": "BancoBI", "esquema": "dbo", "nome": "V_NETA", "definicao": "CREATE VIEW V_NETA AS SELECT * FROM dbo.V_FLUXO"},
        {"banco": "ZERP", "esquema": "dbo", "nome": "V_MESMO_BANCO", "definicao": "SELECT * FROM V_FATURAMENTO"},
        {"banco": "ZERP", "esquema": "dbo", "nome": "V_PARECIDA", "definicao": "SELECT * FROM V_FATURAMENTO_MES"},
        {"banco": "Outro", "esquema": "dbo", "nome": "V_HOMONIMA", "definicao": "SELECT * FROM dbo.V_FATURAMENTO"},
        {"banco": "ZERP", "esquema": "dbo", "nome": "V_FATURAMENTO_USUARIO",
         "definicao": "/* de [ZERP].[dbo].[V_FATURAMENTO] */ SELECT * FROM OPENQUERY([LOOP_VIEWS], 'EXEC VIEWS_DB.dbo.p')"},
    ]
    out = {x["nome"]: x for x in v.indiretas(diretas, outras)}
    assert set(out) == {"V_FLUXO", "V_NETA", "V_MESMO_BANCO"}
    assert out["V_FLUXO"]["servidores"] == ["ERP"] and out["V_FLUXO"]["via"] == ["ZERP.dbo.V_FATURAMENTO"] and out["V_FLUXO"]["indireta"]
    assert out["V_NETA"]["via"] == ["BancoBI.dbo.V_FLUXO"] and out["V_NETA"]["servidores"] == ["ERP"]


def test_montar_bancos_leva_indireta():
    modulos = [{"banco": "BancoBI", "esquema": "dbo", "nome": "V_FLUXO", "servidores": ["ERP"], "indireta": True, "via": ["ZERP.dbo.V_FATURAMENTO"]}]
    x = v.montar_bancos(modulos, [], [])[0]["views"][0]
    assert x["indireta"] and x["via"] == ["ZERP.dbo.V_FATURAMENTO"] and not x["liberada"]
