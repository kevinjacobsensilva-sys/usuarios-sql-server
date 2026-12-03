# Usuários SQL Server

Tela de portal interno para administrar os **logins de um SQL Server sem abrir o SSMS**:
quem tem acesso a quê, há quanto tempo não entra, criação do acesso com bancos, papel e
servidores vinculados, desativação, reset de senha, exclusão, inatividade, férias e desligados do RH,
ação em lote e a liberação de **views** que leem servidor vinculado para quem não tem acesso a ele.

Extraída de um portal corporativo em 06/11/2026, atualizada em 03/12/2026, e **higienizada**: nomes de empresa,
servidores, bancos, logins de serviço, domínio, IPs e pessoas foram trocados por nomes
genéricos (`Empresa`, `SRV-SQL`, `SRV_RM`, `svc_portal_iam`, `10.0.0.10`...). Não há
dados, senhas nem segredos aqui. É uma referência para reaproveitar em outro lugar, não
um projeto que roda sozinho: ela depende do portal hospedeiro (ver os `INTEGRACAO.md`).

## O que tem

| Pasta | Conteúdo |
|---|---|
| `backend/app/services/acessos_sql.py` | Regras e acesso ao SQL Server (pymssql): visão dos logins, criação, bancos/papéis, servidores vinculados, desativar/resetar/excluir, inatividade, pessoa do RH, Excel |
| `backend/app/services/acessos_sql_views.py` | Aba Views: lista as views que leem servidor vinculado (direto ou por outra view), libera por login (modelo ao vivo `_USUARIO` ou tabela + job), conversão em segundo plano, auditoria |
| `backend/app/routers/acessos_sql.py` | Rotas FastAPI (`/usuarios-sql/*`), só para quem tem a tela; escrita exige o nível `/usuarios-sql/editar` |
| `backend/app/services/email_graph.py` | E-mail de usuário e senha pelo Microsoft Graph (app registration, `Mail.Send` de aplicação) |
| `backend/tests/test_acessos_sql.py`, `test_acessos_sql_views.py` | Testes das funções puras (validar login, gerar senha, papel, plano de bancos e de servidores vinculados, montagem da aba Views, views indiretas...) — 47 testes |
| `web/src/app/(bi)/usuarios-sql/` | Tela Next.js: tabela de logins, gaveta com bancos/servidores/pessoa, criação, visão por banco e por servidor vinculado, recortes (férias, desligados, voltaram), ação em lote, aba Views, Excel |
| `deploy/sqlserver/acessos_sql_setup.sql` | Setup do servidor (rodar uma vez como `sa`): login de serviço, tabelas `DBA_Monitor.acesso_sql_*`, Server Audit de logins, jobs do Agent (coleta a cada 15 min, manutenção 02:30) |
| `deploy/sqlserver/acessos_sql_views_setup.sql` | Setup da aba Views (rodar como `sa`, depois do anterior): tabelas `view_erp_cache`/`view_erp_acesso`/`view_usuario`, procedures de conversão e do modelo ao vivo, servidor vinculado de retorno `LOOP_VIEWS`, job de recarga (hora em hora, 06h–18h, seg–sex) |
| `*/INTEGRACAO.md` | Trechos que entram no portal hospedeiro (settings, rotas, catálogo de telas, menu, ícone, workflow de deploy) |

## Como funciona

- A API conecta com um **login de serviço próprio** (`svc_portal_iam`, sysadmin), nunca com a
  credencial de leitura das telas. Variáveis: `PORTAL_SQL_IAM_USER` / `PORTAL_SQL_IAM_PASSWORD`.
- **Último acesso** vem de um Server Audit (`SUCCESSFUL_LOGIN_GROUP`) lido por um job a cada 15 min
  e gravado em `DBA_Monitor.dbo.acesso_sql_login_acesso`.
- **Senha nova** nasce com `MUST_CHANGE` + expiração ligada (exigência do SQL); o job de manutenção
  desliga a expiração depois da primeira troca.
- **Servidores vinculados** têm dois modelos, deduzidos pela linha padrão de `sys.linked_logins`:
  - *lista de bloqueio*: a linha padrão tem credencial; quem **não** entra ganha linha sem credencial.
    Liberar/bloquear não exige senha nenhuma.
  - *lista de permissão*: a linha padrão é "não serão feitas"; quem entra tem linha **com** credencial
    remota. Liberar exige a credencial em `PORTAL_SQL_IAM_LINKED_CREDS`
    (JSON `{"SRV_RM": {"usuario": "...", "senha": "..."}}`); sem ela a tela avisa e não faz.
- **Pessoa do RH**: o login é vinculado à chapa; a ficha vem do banco do RH (TOTVS RM, `RGI_PFUNC`).
  Desligado no RH = aviso na tela (desativar automático é opcional, por configuração).
- **Férias e desligados** (07/11): recortes Férias / Voltaram de férias / Desligados vindos do RH, ação em
  lote (desativar, excluir, ativar) e sino com quem está de férias ou desligado com login ativo. Uma
  exceção por login (ex.: vira PJ) tira a pessoa dos avisos. O job só desativa, nunca exclui.
- Logins protegidos (`sa`, sysadmin, `svc_*`, Windows) só aparecem para leitura.

## Aba Views (13/11 a 18/11/2026)

Para quem **não** está na lista de um servidor vinculado (ERP, RH...) consultar uma view que lê esse
servidor, sem dar acesso ao servidor:

- A aba lista as views que leem servidor vinculado **direto** (`OPENQUERY` ou nome de 4 partes) e as
  **indiretas** (leem outra view que lê). Busca em todos os bancos, filtro de situação e Excel.
- **Modelo ao vivo (padrão das liberações novas):** a tela cria `V_xxx_USUARIO` ao lado da original:
  `SELECT * FROM OPENQUERY([LOOP_VIEWS], 'EXEC VIEWS_DB.dbo.p_usuario_... WITH RESULT SETS (...)')`.
  `LOOP_VIEWS` aponta para o próprio servidor e troca o usuário por um login de serviço que só executa
  essas procedures; a procedure roda `WITH EXECUTE AS OWNER` e lê a original com SQL dinâmico. O
  acesso é o `GRANT SELECT` na view `_USUARIO`; a sincronização refaz os mapeamentos (e a senha do
  login de serviço) quando a lista muda. Sem tabela e sem job.
- **Modelo tabela + job (o primeiro):** a original vira `V_xxx_ERP`, a foto vai para `TB_xxx` e
  `V_xxx` passa a ler a tabela, recarregada de hora em hora. A conversão de view grande roda em
  segundo plano (a tela acompanha o estado).
- Armadilhas: SELECT estático na procedure compila com o login de quem chama (erro 7416); o banco das
  procedures precisa de `TRUSTWORTHY ON` (erro 15274); view com colunas demais não cabe nos 8 mil
  caracteres do `OPENQUERY`; não congelar em tabela view que alimenta carga de outro sistema.

## Para usar em outro lugar

1. Rode `deploy/sqlserver/acessos_sql_setup.sql` no servidor (troque `<<SENHA_SVC_IAM>>`) e, para a
   aba Views, `deploy/sqlserver/acessos_sql_views_setup.sql` (ajuste o banco `VIEWS_DB` e o
   endereço do `LOOP_VIEWS`).
2. Crie os secrets/env: `PORTAL_SQL_IAM_USER`, `PORTAL_SQL_IAM_PASSWORD`, opcionalmente
   `PORTAL_SQL_IAM_LINKED_CREDS` e os do e-mail (`PORTAL_MAIL_*`, `PORTAL_PORTAL_URL`).
3. Encaixe os trechos dos `INTEGRACAO.md` no backend, no front e no deploy.
4. Adapte o que é específico do portal de origem: módulo de permissões por tela, ícones e
   tokens de CSS, nome do banco de RH e dos servidores vinculados.
