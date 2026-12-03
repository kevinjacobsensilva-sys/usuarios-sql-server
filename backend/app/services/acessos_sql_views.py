"""Usuarios SQL Server > Views de servidores vinculados (Kevin, 13/11/2026; nasceu so para o ERP).

Depois que ERP/ERP_QAS/ERP_DEV viraram lista de permissao no servidor, quem ficou fora da lista
perdeu tambem as views que leem o ERP por dentro: o servidor vinculado usa o login de
QUEM CONSULTA, mesmo dentro de view. A saida (script 19 do Kevin) e "tabela + job":

  V_xxx_ERP   a view original, que le o ERP (so o job usa)
  TB_xxx      foto da view, recarregada de hora em hora (job "_Views ERP -> tabelas")
  V_xxx       SELECT da TB_xxx: mesmo nome, quem tem leitura consulta sem ERP

As procedures ficam em DBA_Monitor (p_view_erp_converter / _recarregar / _desfazer) e a
lista em DBA_Monitor.dbo.view_erp_cache. Esta parte da tela:

  - lista, por banco, as views que leem o ERP e as ja liberadas;
  - libera uma view para logins escolhidos: converte (se ainda le o ERP) e da
    GRANT SELECT so naquela view -- liberacao individual, pedido do Kevin p/ auditoria;
  - retira (REVOKE), recarrega agora, desfaz.

Cada liberacao exige "pedido por" e "motivo" e vai para o historico da tela
(acesso_sql_evento) e para DBA_Monitor.dbo.view_erp_acesso.

13/11/2026 (Kevin): vale para QUALQUER servidor vinculado, nao so ERP/ERP_QAS/ERP_DEV -- "se alguem
quiser uma consulta no SRV_RM, eu faco uma view pra ele e ele consulta a view". Fora so os
abertos a todos (QAS, QAS TESTE): quem consulta ja passa. O lado do banco e o script 20 (o
converter aceita qualquer servidor). Os nomes view_erp_* e o sufixo _ERP ficaram do primeiro uso.

16/11/2026 (Kevin): "tabela + job" infla o servidor e a foto de hora em hora briga com as cargas do
Portal. Liberacao NOVA passa a ser AO VIVO (script 30), sem tabela e sem job:

  V_xxx            a original, intocada (quem esta na lista do servidor vinculado segue nela)
  V_xxx_USUARIO    criada ao lado: OPENQUERY([LOOP_VIEWS], 'EXEC VIEWS_DB.dbo.p_usuario_...')
  p_usuario_...    no banco VIEWS_DB, EXECUTE AS OWNER: le a original com um login da lista

O GRANT SELECT vai na V_xxx_USUARIO e e ela que o usuario consulta. DBA_Monitor.dbo.view_usuario
guarda o par; p_view_usuario_criar / _sincronizar / _remover fazem o servico. As views ja liberadas
no modelo de tabela continuam como estao ate serem desfeitas.
"""
from __future__ import annotations

import re
import threading
from typing import Callable, Optional, Sequence

from app.services import acessos_sql as base
from app.services.acessos_sql import Invalido, Quem, _linhas, em_thread, ident, lit

SERVIDORES_ERP = ("ERP", "ERP_QAS", "ERP_DEV")   # o padrao quando a lista do servidor nao vem (testes)
SUFIXO = "_ERP"


# ---------------------------------------------------------------- funcoes puras
def _rx_servidor(nome: str) -> re.Pattern:
    """OPENQUERY(NOME, ...) / OPENQUERY([NOME], ...) / [NOME].banco.esquema.objeto / NOME.banco.esquema.objeto
    (sem colchete so quando o nome e um identificador simples; exige as 4 partes para nao pegar banco.esquema.tabela)."""
    n = re.escape(nome).replace(r"\ ", r"\s*").replace(" ", r"\s*")
    partes = [rf"OPENQUERY\s*\(\s*\[?{n}\]?\s*,", rf"\[{n}\]\s*\."]
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", nome):
        partes.append(rf"(?<![\w\].\[]){n}\s*\.\s*\[?[\w ]+\]?\s*\.\s*(\[?[\w ]*\]?)\s*\.\s*\[?\w")
    return re.compile("|".join(partes), re.I)


def servidores_em(definicao: Optional[str], servidores: Sequence[str] = SERVIDORES_ERP) -> list[str]:
    """Quais servidores vinculados a definicao usa (vazio = nao le servidor vinculado)."""
    d = definicao or ""
    return sorted({s for s in servidores if _rx_servidor(s).search(d)}, key=str.lower)


def servidores_erp_em(definicao: Optional[str]) -> list[str]:
    """Compatibilidade: so a familia ERP."""
    return [s.upper() for s in servidores_em(definicao, SERVIDORES_ERP)]


_RX_IDENT = re.compile(r"[A-Za-z_][\w$#]*")


def indiretas(diretas: Sequence[dict], outras: Sequence[dict], niveis: int = 6) -> list[dict]:
    """Views que NAO tem servidor vinculado na definicao mas leem uma view que tem (ou outra indireta).
    16/11/2026 (Kevin): BancoBI.dbo.V_FLUXO_FATURAMENTO le ZERP.dbo.V_FATURAMENTO, que le o ERP --
    quem esta fora da lista toma o mesmo erro nela, e ela nao aparecia para liberar.

    `diretas`: {banco, esquema, nome, servidores}; `outras`: {banco, esquema, nome, definicao}.
    Casa pelo nome: no MESMO banco basta o nome aparecer; em outro banco exige banco.esquema.nome.
    As views _USUARIO (que leem o LOOP_VIEWS) ficam de fora: sao a liberacao, nao algo a liberar."""
    marcadas = [dict(d) for d in diretas]
    pend = []
    for o in outras:
        d = o.get("definicao") or ""
        if "LOOP_VIEWS" in d.upper():
            continue
        pend.append((o, d, {t.upper() for t in _RX_IDENT.findall(d)}))
    novas: list[dict] = []
    fronteira = marcadas
    for _ in range(niveis):
        por_nome: dict[str, list[dict]] = {}
        for m in fronteira:
            por_nome.setdefault(m["nome"].upper(), []).append(m)
        achadas, resto = [], []
        for o, d, tokens in pend:
            srv: set[str] = set()
            via: list[str] = []
            for nome in tokens & por_nome.keys():
                for m in por_nome[nome]:
                    if m["banco"] == o["banco"] and m["nome"].upper() == o["nome"].upper() and m["esquema"] == o["esquema"]:
                        continue
                    if m["banco"] != o["banco"]:
                        rx = (rf"\[?{re.escape(m['banco'])}\]?\s*\.\s*\[?(?:{re.escape(m['esquema'])})?\]?\s*\.\s*"
                              rf"\[?{re.escape(m['nome'])}\]?(?![\w$#])")
                        if not re.search(rx, d, re.I):
                            continue
                    srv.update(m["servidores"])
                    via.append(f"{m['banco']}.{m['esquema']}.{m['nome']}")
            if via:
                achadas.append({"banco": o["banco"], "esquema": o["esquema"], "nome": o["nome"],
                                "servidores": sorted(srv, key=str.lower), "indireta": True, "via": sorted(set(via), key=str.lower)})
            else:
                resto.append((o, d, tokens))
        if not achadas:
            break
        novas.extend(achadas)
        fronteira, pend = achadas, resto
    return novas


def tabela_de(view: str) -> str:
    """Nome da tabela-foto: V_DEPARA_ITENS -> TB_DEPARA_ITENS (mesma regra do script 19)."""
    return "TB_" + (view[2:] if view.upper().startswith("V_") else view)


def plano_grants(atuais: set[str], desejados: set[str]) -> tuple[list[str], list[str]]:
    """-> (liberar, retirar), em ordem alfabetica."""
    return sorted(desejados - atuais, key=str.lower), sorted(atuais - desejados, key=str.lower)


def montar_bancos(modulos: Sequence[dict], cache: Sequence[dict], grants: Sequence[dict],
                  rodando: Optional[set] = None, usuario: Optional[Sequence[dict]] = None) -> list[dict]:
    """Junta (a) as views que leem o ERP, (b) as ja liberadas (view_erp_cache) e (c) os GRANT
    explicitos, numa lista por banco. A copia V_xxx_ERP de uma view liberada nao aparece
    sozinha: ela E a view liberada.

    16/11/2026: view no cache (ativo) que AINDA le servidor vinculado = liberacao que nao terminou
    (a conversao parou no meio): `incompleta`, nao `liberada`. `rodando` = conversoes/recargas em curso.

    `usuario` = linhas de view_usuario (modelo ao vivo): a view fica `liberada` com `modo` "usuario",
    `view_usuario` e o nome que o usuario consulta e `concedidos` sao os GRANTs DELA, nao os da original."""
    rodando = rodando or set()
    ao_vivo = {(u["banco"], u["esquema"], u["view_nome"]): u["view_usuario"] for u in (usuario or [])}
    em_cache = {(c["banco"], c["esquema"], c["view_nome"]): c for c in cache}
    concedidos: dict[tuple[str, str, str], list[str]] = {}
    for g in grants:
        concedidos.setdefault((g["banco"], g["esquema"], g["view_nome"]), []).append(g["login"])

    views: dict[tuple[str, str, str], dict] = {}
    for m in modulos:
        chave = (m["banco"], m["esquema"], m["nome"])
        if m["nome"].upper().endswith(SUFIXO):
            orig = (m["banco"], m["esquema"], m["nome"][: -len(SUFIXO)])
            if orig in em_cache:
                continue
        views[chave] = {"servidores": m["servidores"], "indireta": bool(m.get("indireta")), "via": m.get("via") or []}
    le_ls = set(views)
    for chave, c in em_cache.items():
        views.setdefault(chave, {"servidores": []})

    por_banco: dict[str, list[dict]] = {}
    for (banco, esquema, nome), v in views.items():
        c = em_cache.get((banco, esquema, nome))
        ativo = bool(c and c.get("ativo"))
        vu = ao_vivo.get((banco, esquema, nome))
        liberada = bool(vu) or (ativo and (banco, esquema, nome) not in le_ls)
        por_banco.setdefault(banco, []).append({
            "banco": banco, "esquema": esquema, "nome": nome,
            "servidores": v["servidores"],
            "indireta": bool(v.get("indireta")),
            "via": v.get("via") or [],
            "liberada": liberada,
            "modo": "usuario" if vu else ("tabela" if liberada else None),
            "view_usuario": vu,
            "incompleta": ativo and not liberada and not vu,
            "liberando": (banco, esquema, nome) in rodando,
            "tabela": tabela_de(nome) if c and not vu else None,
            "ultima_carga": c.get("ultima_carga") if c else None,
            "linhas": c.get("linhas") if c else None,
            "segundos": c.get("segundos") if c else None,
            "erro": c.get("erro") if c else None,
            "liberada_por": c.get("liberada_por") if c else None,
            "pedido_por": c.get("pedido_por") if c else None,
            "motivo": c.get("motivo") if c else None,
            "liberada_em": c.get("criado_em") if c else None,
            "concedidos": sorted(concedidos.get((banco, esquema, vu or nome), []), key=str.lower),
        })
    out = []
    for banco in sorted(por_banco, key=str.lower):
        lista = sorted(por_banco[banco], key=lambda x: x["nome"].lower())
        out.append({
            "banco": banco,
            "views": lista,
            "total": len(lista),
            "liberadas": sum(1 for x in lista if x["liberada"]),
            "concedidos": sum(len(x["concedidos"]) for x in lista),
        })
    return out


# ---------------------------------------------------------------- leitura
def _setup_ok(cur) -> bool:
    cur.execute("SELECT CASE WHEN OBJECT_ID('DBA_Monitor.dbo.view_erp_cache', 'U') IS NOT NULL "
                "AND OBJECT_ID('DBA_Monitor.dbo.p_view_erp_converter', 'P') IS NOT NULL THEN 1 ELSE 0 END AS ok")
    return bool(_linhas(cur)[0]["ok"])


def _usuario_ok(cur) -> bool:
    """Script 30 aplicado (modelo ao vivo)? Sem ele, a liberacao nova cai no modelo de tabela."""
    cur.execute("SELECT CASE WHEN OBJECT_ID('DBA_Monitor.dbo.view_usuario', 'U') IS NOT NULL "
                "AND OBJECT_ID('DBA_Monitor.dbo.p_view_usuario_criar', 'P') IS NOT NULL THEN 1 ELSE 0 END AS ok")
    return bool(_linhas(cur)[0]["ok"])


def _ler_usuario(cur) -> list[dict]:
    if not _usuario_ok(cur):
        return []
    cur.execute("SELECT banco, esquema, view_nome, view_usuario FROM DBA_Monitor.dbo.view_usuario")
    return _linhas(cur)


def _view_usuario_de(cur, banco: str, esquema: str, view: str) -> Optional[str]:
    if not _usuario_ok(cur):
        return None
    cur.execute("SELECT view_usuario FROM DBA_Monitor.dbo.view_usuario WHERE banco = %s AND esquema = %s AND view_nome = %s",
                (banco, esquema, view))
    r = _linhas(cur)
    return r[0]["view_usuario"] if r else None


def _tem_coluna(cur, tabela: str, coluna: str) -> bool:
    cur.execute("SELECT COL_LENGTH(%s, %s) AS c", (tabela, coluna))
    return _linhas(cur)[0]["c"] is not None


def _ler_cache(cur) -> list[dict]:
    extra = ", liberada_por, pedido_por, motivo" if _tem_coluna(cur, "DBA_Monitor.dbo.view_erp_cache", "pedido_por") else ""
    cur.execute(f"SELECT banco, esquema, view_nome, ativo, criado_em, ultima_carga, linhas, segundos, erro{extra} "
                "FROM DBA_Monitor.dbo.view_erp_cache")
    return _linhas(cur)


# Conversao e recarga rodam em segundo plano, numa sessao com este program_name: a de view grande
# passa de 90 s (V_FATURAMENTO: 1,6 mi linhas, ~5 min) e a tela cortava no meio (16/11/2026).
# Pelo program_name qualquer replica da API sabe o que esta rodando.
PREFIXO_APP = "portal_view|"


def app_de(banco: str, esquema: str, view: str) -> str:
    return f"{PREFIXO_APP}{banco}.{esquema}.{view}"


def chave_do_app(nome: Optional[str]) -> Optional[tuple]:
    if not nome or not nome.startswith(PREFIXO_APP):
        return None
    partes = nome[len(PREFIXO_APP):].split(".", 2)
    return tuple(partes) if len(partes) == 3 else None


def _rodando(cur) -> set:
    cur.execute("SELECT DISTINCT program_name AS p FROM sys.dm_exec_sessions WHERE program_name LIKE %s",
                (PREFIXO_APP.replace("|", "[|]") + "%",))
    return {k for k in (chave_do_app(r["p"]) for r in _linhas(cur)) if k}


def _servidores(cur) -> list[str]:
    """Servidores vinculados do servidor, menos os abertos a todos (QAS, QAS TESTE): nesses ninguem e barrado."""
    cur.execute("SELECT name FROM sys.servers WHERE is_linked = 1 ORDER BY name")
    return [r["name"] for r in _linhas(cur) if r["name"] not in base.LS_ABERTOS and r["name"] not in base.LS_OCULTOS]


def _ler_um_banco(b: str, servidores: Sequence[str]) -> tuple[list[dict], list[dict], list[dict]]:
    """Views que leem servidor vinculado e GRANTs de um banco, numa conexao propria (roda em paralelo).
    Banco offline ou em restauracao nao derruba a lista: volta vazio."""
    modulos: list[dict] = []
    grants: list[dict] = []
    outras: list[dict] = []     # views sem servidor vinculado na definicao: candidatas a "indireta"
    db = ident(b)
    conn = None
    try:
        conn = base._conectar()
        cur = conn.cursor()
        # Todas as views do banco, sem LIKE: filtrar no SQL custava ~3 s por banco (LIKE em
        # nvarchar(max) de cada modulo); trazer as definicoes e filtrar aqui leva ~0,2 s.
        cur.execute(
            f"SELECT s.name AS esquema, o.name AS nome, m.definition AS definicao "
            f"FROM {db}.sys.views o JOIN {db}.sys.sql_modules m ON m.object_id = o.object_id "
            f"JOIN {db}.sys.schemas s ON s.schema_id = o.schema_id")
        for r in _linhas(cur):
            srv = servidores_em(r["definicao"], servidores)
            if srv:
                modulos.append({"banco": b, "esquema": r["esquema"], "nome": r["nome"], "servidores": srv})
            else:
                outras.append({"banco": b, "esquema": r["esquema"], "nome": r["nome"], "definicao": r["definicao"]})
        cur.execute(
            f"SELECT s.name AS esquema, o.name AS view_nome, sp.name AS login "
            f"FROM {db}.sys.database_permissions p "
            f"JOIN {db}.sys.objects o ON o.object_id = p.major_id AND o.type = 'V' "
            f"JOIN {db}.sys.schemas s ON s.schema_id = o.schema_id "
            f"JOIN {db}.sys.database_principals u ON u.principal_id = p.grantee_principal_id "
            f"JOIN sys.server_principals sp ON sp.sid = u.sid "
            f"WHERE p.class = 1 AND p.permission_name = 'SELECT' AND p.state IN ('G', 'W')")
        for r in _linhas(cur):
            grants.append({"banco": b, **r})
    except Exception as exc:  # noqa: BLE001
        base.logger.warning("views de servidor vinculado: banco {} ignorado ({})", b, str(exc)[:120])
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
    return modulos, grants, outras


def _ler_modulos_e_grants(bancos: Sequence[str], servidores: Sequence[str]) -> tuple[list[dict], list[dict]]:
    """Os bancos em paralelo (13/11/2026: com LIKE no SQL e em serie eram ~3 s por banco, 28 bancos -> a lista
    passava de 4 min e o proxy devolvia 502)."""
    from concurrent.futures import ThreadPoolExecutor

    modulos: list[dict] = []
    grants: list[dict] = []
    outras: list[dict] = []
    with ThreadPoolExecutor(max_workers=PARALELO) as ex:
        for m, g, o in ex.map(lambda b: _ler_um_banco(b, servidores), bancos):
            modulos.extend(m)
            grants.extend(g)
            outras.extend(o)
    return modulos + indiretas(modulos, outras), grants


PARALELO = 8
CACHE_SEGUNDOS = 600
_CACHE: dict = {"em": 0.0, "dados": None, "tarefa": None}


def invalidar() -> None:
    """Depois de liberar, retirar, recarregar ou desfazer: a proxima leitura vai ao banco."""
    _CACHE["em"], _CACHE["dados"] = 0.0, None


async def _ler_do_banco() -> dict:
    import time
    from datetime import datetime, timezone

    def fn(cur):
        ok = _setup_ok(cur)
        bancos = base._bancos_validos(cur)
        servidores = _servidores(cur)
        modulos, grants = _ler_modulos_e_grants(bancos, servidores)
        cache = _ler_cache(cur) if ok else []
        return (ok, servidores, montar_bancos(modulos, cache, grants, _rodando(cur), _ler_usuario(cur)),
                (_ler_liberacoes(cur) if ok else []))

    ok, servidores, lista, liberacoes = await em_thread(fn)
    dados = {"ok": True, "setup_ok": ok, "servidores": servidores, "bancos": lista, "liberacoes": liberacoes,
             "lido_em": datetime.now(timezone.utc).isoformat()}
    _CACHE["em"], _CACHE["dados"] = time.monotonic(), dados
    return dados


async def _renovar_no_fundo() -> None:
    try:
        await _ler_do_banco()
    except Exception as exc:  # noqa: BLE001 -- fica a lista anterior; a proxima abertura tenta de novo
        base.logger.warning("views de servidor vinculado: renovacao em segundo plano falhou ({})", str(exc)[:160])
    finally:
        _CACHE["tarefa"] = None


async def manter_aquecido() -> None:
    """Laco do lifespan da API: le a lista ao subir e a cada 10 min, para nem a primeira abertura
    da aba esperar. Sem o login da tela configurado (PORTAL_SQL_IAM_*), nao faz nada."""
    import asyncio

    from app.core.config import get_settings

    if not get_settings().sql_iam_configurado:
        return
    await asyncio.sleep(60)   # deixa a API terminar de subir e o healthcheck passar
    while True:
        try:
            await _ler_do_banco()
        except Exception as exc:  # noqa: BLE001
            base.logger.warning("views de servidor vinculado: aquecimento falhou ({})", str(exc)[:160])
        await asyncio.sleep(CACHE_SEGUNDOS)


async def listar(atualizar: bool = False) -> dict:
    """A varredura e pesada (todas as views de todos os bancos, ~7 s): fica em memoria.
    Ate 10 min devolve direto; depois devolve a lista guardada NA HORA e renova em segundo plano
    (a tela nao espera). So espera quem pede `atualizar` (botao Atualizar, depois de liberar)
    ou a primeira abertura depois de a API reiniciar."""
    import asyncio
    import time

    if atualizar or _CACHE["dados"] is None:
        return await _ler_do_banco()
    if time.monotonic() - _CACHE["em"] >= CACHE_SEGUNDOS and _CACHE.get("tarefa") is None:
        _CACHE["tarefa"] = asyncio.create_task(_renovar_no_fundo())
    return _CACHE["dados"]


def _ler_liberacoes(cur) -> list[dict]:
    """A ultima liberacao de cada login em cada view (quem, quando, pedido por, motivo), para o Excel."""
    try:
        cur.execute("""
SELECT banco, esquema, view_nome, login, em, por, pedido_por, motivo FROM (
  SELECT a.*, ROW_NUMBER() OVER (PARTITION BY banco, esquema, view_nome, login ORDER BY id DESC) AS rn
  FROM DBA_Monitor.dbo.view_erp_acesso a WHERE acao = 'liberar' AND login IS NOT NULL) x
WHERE rn = 1""")
        return _linhas(cur)
    except Exception as exc:  # noqa: BLE001
        base.logger.warning("view_erp_acesso nao lido: {}", str(exc)[:120])
        return []


def linhas_excel(views: dict, logins: Sequence[dict]) -> list[list]:
    """Aba "Views liberadas": uma linha por login com acesso individual a cada view (e uma linha
    sem login para a view liberada que ainda nao tem ninguem)."""
    pessoa = {x["login"]: (x.get("pessoa") or {}).get("nome") for x in logins}
    lib = {(l["banco"], l["esquema"], l["view_nome"], l["login"]): l for l in views.get("liberacoes") or []}
    out: list[list] = []
    for b in views.get("bancos") or []:
        for v in b["views"]:
            if not v["concedidos"] and not v["liberada"]:
                continue
            base_ = [v["banco"], v["esquema"], v["nome"], ", ".join(v["servidores"]),
                     ("ao vivo pela view " + v["view_usuario"]) if v.get("view_usuario")
                     else ("lê a tabela " + (v["tabela"] or "") if v["liberada"] else "lê o servidor direto"),
                     v["ultima_carga"], v["linhas"], v["erro"], v["liberada_em"], v["liberada_por"], v["pedido_por"], v["motivo"]]
            for login in v["concedidos"] or [None]:
                l = lib.get((v["banco"], v["esquema"], v["nome"], login)) or {}
                out.append(base_[:3] + [login, pessoa.get(login) if login else None] + base_[3:]
                           + [l.get("em"), l.get("por"), l.get("pedido_por"), l.get("motivo")])
    return out


# ---------------------------------------------------------------- escrita
def _exigir_setup(cur) -> None:
    if not _setup_ok(cur):
        raise Invalido("Rode antes o script 19 no servidor (Auditoria Acessos SQL/19_views_erp_em_tabela_generico), como sa.", "setup_views_erp")


def _definicao(cur, banco: str, esquema: str, view: str) -> Optional[str]:
    db = ident(banco)
    cur.execute(f"SELECT m.definition AS d FROM {db}.sys.sql_modules m JOIN {db}.sys.objects o ON o.object_id = m.object_id "
                f"JOIN {db}.sys.schemas s ON s.schema_id = o.schema_id WHERE o.type = 'V' AND s.name = %s AND o.name = %s",
                (esquema, view))
    r = _linhas(cur)
    return r[0]["d"] if r else None


def _registro_cache(cur, banco: str, esquema: str, view: str) -> Optional[dict]:
    cur.execute("SELECT ativo FROM DBA_Monitor.dbo.view_erp_cache WHERE banco = %s AND esquema = %s AND view_nome = %s",
                (banco, esquema, view))
    r = _linhas(cur)
    return r[0] if r else None


def _validar_view(cur, banco: str, esquema: str, view: str) -> str:
    """-> 'usuario' (ao vivo, tem V_x_USUARIO) | 'liberada' (tabela) | 'incompleta' (no cache mas ainda le o
    servidor: parou no meio) | 'liberando' (conversao/recarga rodando) | 'nao_liberada'.
    Erra se nao existe ou nao le servidor vinculado."""
    if banco not in base._bancos_validos(cur):
        raise Invalido(f"Banco desconhecido: {banco}")
    d = _definicao(cur, banco, esquema, view)
    if d is None:
        raise Invalido(f"View {banco}.{esquema}.{view} nao encontrada.", "nao_existe")
    if (banco, esquema, view) in _rodando(cur):
        return "liberando"
    if _view_usuario_de(cur, banco, esquema, view):
        return "usuario"
    reg = _registro_cache(cur, banco, esquema, view)
    le = bool(servidores_em(d, _servidores(cur))) or _e_indireta(banco, esquema, view)
    if reg and reg["ativo"]:
        return "incompleta" if le else "liberada"
    if not le:
        raise Invalido(f"{view} nao le servidor vinculado: quem tem leitura no banco ja consulta, nao ha o que liberar.", "nao_le_ls")
    return "nao_liberada"


def _e_indireta(banco: str, esquema: str, view: str) -> bool:
    """A lista guardada marcou esta view como leitora de servidor vinculado por outra view?"""
    for b in (_CACHE.get("dados") or {}).get("bancos") or []:
        if b["banco"] == banco:
            return any(x["esquema"] == esquema and x["nome"] == view and x.get("indireta") for x in b["views"])
    return False


def texto_do_erro(exc: Exception) -> str:
    """Mensagem do SQL Server sem o envelope do pymssql."""
    det = getattr(exc, "detail", None)
    if isinstance(det, dict) and det.get("message"):
        return str(det["message"])[:480]
    msg = str(exc)
    m = re.search(r"\((\d+), b?['\"](.+?)(?:DB-Lib error|['\"]\))", msg, re.S)
    return (m.group(2) if m else msg)[:480].strip()


def _no_fundo(q: Quem, banco: str, esquema: str, view: str, fn: Callable) -> None:
    """Roda fn(cursor) numa thread, conexao propria SEM limite de tempo. Erro vai para o historico
    (view_erp_acesso, acao 'erro'), que a rota de estado mostra na tela."""
    def corre():
        conn = None
        try:
            conn = base._conectar(timeout=0, appname=app_de(banco, esquema, view))
            fn(conn.cursor())
        except Exception as exc:  # noqa: BLE001
            texto = texto_do_erro(exc)[:480]
            base.logger.error("views: {}.{}.{} em segundo plano falhou: {}", banco, esquema, view, texto)
            try:
                c2 = base._conectar()
                try:
                    _log(c2.cursor(), q, banco, esquema, view, None, "erro", None, texto)
                finally:
                    c2.close()
            except Exception:  # noqa: BLE001
                pass
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass
            invalidar()

    threading.Thread(target=corre, name=f"view-{view}", daemon=True).start()


def _proc(cur, sql: str, params: tuple) -> None:
    """EXEC de procedure do script 19: o RAISERROR/THROW dela vira mensagem da tela (400), nao 503."""
    try:
        cur.execute(sql, params)
        while cur.nextset():
            pass
    except Exception as exc:  # noqa: BLE001
        msg = str(exc)
        m = re.search(r"\((\d+), b?['\"](.+?)(?:DB-Lib error|['\"]\))", msg, re.S)
        raise Invalido((m.group(2) if m else msg)[:400].strip(), "proc_view_erp") from exc


def _converter(cur, q: Quem, banco: str, esquema: str, view: str, pedido_por: str, motivo: str) -> None:
    if _tem_coluna(cur, "DBA_Monitor.dbo.view_erp_cache", "pedido_por"):
        _proc(cur, "EXEC DBA_Monitor.dbo.p_view_erp_converter @banco = %s, @view = %s, @esquema = %s, "
                   "@por = %s, @pedido_por = %s, @motivo = %s",
              (banco, view, esquema, q.email[:254], pedido_por[:200], motivo[:500]))
    else:
        _proc(cur, "EXEC DBA_Monitor.dbo.p_view_erp_converter @banco = %s, @view = %s, @esquema = %s", (banco, view, esquema))


def _usuario_no_banco(cur, banco: str, login: str, criar: bool) -> Optional[str]:
    """Nome do usuario do banco ligado ao login (pelo SID: pode ter outro nome). Cria se pedir."""
    db = ident(banco)
    cur.execute(f"SELECT u.name FROM {db}.sys.database_principals u WHERE u.sid = SUSER_SID(%s)", (login,))
    r = _linhas(cur)
    if r:
        return r[0]["name"]
    if not criar:
        return None
    cur.execute(f"USE {db}; CREATE USER {ident(login)} FOR LOGIN {ident(login)}; USE master;")
    return login


def _grants_atuais(cur, banco: str, esquema: str, view: str) -> set[str]:
    db = ident(banco)
    cur.execute(
        f"SELECT sp.name AS login FROM {db}.sys.database_permissions p "
        f"JOIN {db}.sys.database_principals u ON u.principal_id = p.grantee_principal_id "
        f"JOIN sys.server_principals sp ON sp.sid = u.sid "
        f"WHERE p.class = 1 AND p.major_id = OBJECT_ID(%s) AND p.permission_name = 'SELECT' AND p.state IN ('G', 'W')",
        (f"{ident(banco)}.{ident(esquema)}.{ident(view)}",))
    return {r["login"] for r in _linhas(cur)}


def _log(cur, q: Quem, banco: str, esquema: str, view: str, login: Optional[str], acao: str,
         pedido_por: Optional[str], motivo: Optional[str]) -> None:
    alvo = f"{banco}.{esquema}.{view}"
    det = f"{alvo}: {acao}" + (f" · pedido por {pedido_por}" if pedido_por else "") + (f" · {motivo}" if motivo else "")
    base._evento(cur, q, "view_erp", login or alvo, det)
    try:
        cur.execute("IF OBJECT_ID('DBA_Monitor.dbo.view_erp_acesso', 'U') IS NOT NULL "
                    "INSERT INTO DBA_Monitor.dbo.view_erp_acesso (por, banco, esquema, view_nome, login, acao, pedido_por, motivo) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                    (q.email[:254], banco, esquema, view, login, acao[:40], (pedido_por or "")[:200] or None, (motivo or "")[:500] or None))
    except Exception as exc:  # noqa: BLE001
        base.logger.warning("view_erp_acesso nao gravado: {}", str(exc)[:120])


async def salvar_acessos(q: Quem, banco: str, esquema: str, view: str, logins: Sequence[str],
                         pedido_por: str, motivo: str) -> dict:
    pedido_por, motivo = (pedido_por or "").strip(), (motivo or "").strip()
    if not pedido_por or not motivo:
        raise Invalido("Informe quem pediu e o motivo: fica no historico da liberacao.", "auditoria")

    def fn(cur):
        _exigir_setup(cur)
        est = _validar_view(cur, banco, esquema, view)
        if est == "liberando":
            raise Invalido(f"{view} ainda esta carregando; espere terminar.", "liberando")
        desejados = {l.strip() for l in logins if l and l.strip()}
        for l in desejados:
            if not base._login_existe(cur, l):
                raise Invalido(f"Login {l} nao existe.", "nao_existe")
        if est == "usuario" or (est == "nao_liberada" and desejados and _usuario_ok(cur)):
            # modelo ao vivo: cria a V_x_USUARIO (na 1a vez), GRANT nela e acerta o LOOP_VIEWS. Nao copia dado: e rapido.
            if est != "usuario":
                _proc(cur, "EXEC DBA_Monitor.dbo.p_view_usuario_criar @banco = %s, @view = %s, @esquema = %s, "
                           "@por = %s, @pedido_por = %s, @motivo = %s",
                      (banco, view, esquema, q.email[:254], pedido_por[:200], motivo[:500]))
                _log(cur, q, banco, esquema, view, None, "criar_usuario", pedido_por, motivo)
            vu = _view_usuario_de(cur, banco, esquema, view)
            feitos = _aplicar_grants(cur, q, banco, esquema, view, desejados, pedido_por, motivo, objeto=vu)
            _proc(cur, "EXEC DBA_Monitor.dbo.p_view_usuario_sincronizar", ())
            return False, feitos, vu
        if est == "nao_liberada" and _e_indireta(banco, esquema, view):
            raise Invalido("View que le o servidor vinculado por outra view so e liberada no modelo ao vivo: "
                           "rode o script 30 no servidor.", "setup_views_usuario")
        if est != "liberada" and desejados:
            # modelo de tabela (script 30 ausente, ou liberacao antiga que parou no meio): converte + GRANT em segundo plano
            def converter_e_liberar(c):
                _converter(c, q, banco, esquema, view, pedido_por, motivo)
                _log(c, q, banco, esquema, view, None, "converter", pedido_por, motivo)
                _aplicar_grants(c, q, banco, esquema, view, desejados, pedido_por, motivo)
            _no_fundo(q, banco, esquema, view, converter_e_liberar)
            return True, [f"{view}: liberacao em andamento (copia a view do servidor vinculado; view grande leva minutos)"], None
        return False, _aplicar_grants(cur, q, banco, esquema, view, desejados, pedido_por, motivo), None

    em_andamento, feitos, vu = await em_thread(fn)
    invalidar()
    return {"ok": True, "feitos": feitos, "em_andamento": em_andamento, "view_usuario": vu}


def _aplicar_grants(cur, q: Quem, banco: str, esquema: str, view: str, desejados: set,
                    pedido_por: str, motivo: str, objeto: Optional[str] = None) -> list:
    """`objeto` = a view que recebe o GRANT quando nao e a propria (modelo ao vivo: a V_x_USUARIO).
    O historico continua no nome da view original."""
    feitos: list = []
    alvo = objeto or view
    atuais = _grants_atuais(cur, banco, esquema, alvo)
    liberar, retirar = plano_grants(atuais, desejados)
    obj = f"{ident(esquema)}.{ident(alvo)}"
    for l in liberar:
        u = _usuario_no_banco(cur, banco, l, criar=True)
        cur.execute(f"USE {ident(banco)}; GRANT SELECT ON {obj} TO {ident(u)}; USE master;")
        _log(cur, q, banco, esquema, view, l, "liberar", pedido_por, motivo)
        feitos.append(f"{l}: liberado")
    for l in retirar:
        u = _usuario_no_banco(cur, banco, l, criar=False)
        if u:
            cur.execute(f"USE {ident(banco)}; REVOKE SELECT ON {obj} FROM {ident(u)}; USE master;")
        _log(cur, q, banco, esquema, view, l, "retirar", pedido_por, motivo)
        feitos.append(f"{l}: retirado")
    return feitos


async def estado(banco: str, esquema: str, view: str) -> dict:
    """Leve (1 view): a gaveta pergunta a cada poucos segundos enquanto a liberacao/recarga roda."""
    def fn(cur):
        _exigir_setup(cur)
        est = _validar_view(cur, banco, esquema, view)
        cur.execute("SELECT ultima_carga, linhas, segundos, erro FROM DBA_Monitor.dbo.view_erp_cache "
                    "WHERE banco = %s AND esquema = %s AND view_nome = %s", (banco, esquema, view))
        reg = (_linhas(cur) or [{}])[0]
        cur.execute("SELECT TOP 1 acao, motivo FROM DBA_Monitor.dbo.view_erp_acesso "
                    "WHERE banco = %s AND esquema = %s AND view_nome = %s ORDER BY id DESC", (banco, esquema, view))
        ult = (_linhas(cur) or [{}])[0]
        erro = ult.get("motivo") if ult.get("acao") == "erro" and est != "liberando" else None
        return {"ok": True, "estado": "liberada" if est == "usuario" else est,
                "modo": "usuario" if est == "usuario" else None,
                "view_usuario": _view_usuario_de(cur, banco, esquema, view) if est == "usuario" else None,
                "ultima_carga": reg.get("ultima_carga"), "linhas": reg.get("linhas"),
                "segundos": reg.get("segundos"), "erro_carga": reg.get("erro"), "erro": erro}

    return await em_thread(fn)


async def recarregar(q: Quem, banco: str, esquema: str, view: str) -> dict:
    def fn(cur):
        _exigir_setup(cur)
        est = _validar_view(cur, banco, esquema, view)
        if est == "liberando":
            raise Invalido(f"{view} ja esta carregando.", "liberando")
        if est == "usuario":
            raise Invalido(f"{view} e consultada ao vivo: nao ha tabela para recarregar.", "ao_vivo")
        if est != "liberada":
            raise Invalido(f"{view} ainda le o servidor vinculado direto: libere (ou conclua a liberacao) antes.", "nao_liberada")

        def recarga(c):
            _proc(c, "EXEC DBA_Monitor.dbo.p_view_erp_recarregar @banco = %s, @esquema = %s, @view = %s", (banco, esquema, view))
            _log(c, q, banco, esquema, view, None, "recarregar", None, None)
        _no_fundo(q, banco, esquema, view, recarga)

    await em_thread(fn)
    invalidar()
    return {"ok": True, "em_andamento": True}


async def desfazer(q: Quem, banco: str, esquema: str, view: str, motivo: str) -> dict:
    motivo = (motivo or "").strip()
    if not motivo:
        raise Invalido("Informe o motivo para desfazer.", "auditoria")

    def fn(cur):
        _exigir_setup(cur)
        est = _validar_view(cur, banco, esquema, view)
        if est == "liberando":
            raise Invalido(f"{view} esta carregando; espere terminar para desfazer.", "liberando")
        if est == "nao_liberada":
            raise Invalido(f"{view} nao esta liberada.", "nao_liberada")
        if est == "usuario":
            _proc(cur, "EXEC DBA_Monitor.dbo.p_view_usuario_remover @banco = %s, @view = %s, @esquema = %s", (banco, view, esquema))
            _log(cur, q, banco, esquema, view, None, "desfazer", None, motivo)
            return
        _proc(cur, "EXEC DBA_Monitor.dbo.p_view_erp_desfazer @banco = %s, @view = %s, @esquema = %s", (banco, view, esquema))
        _log(cur, q, banco, esquema, view, None, "desfazer", None, motivo)

    await em_thread(fn)
    invalidar()
    return {"ok": True}
