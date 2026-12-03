/* =====================================================================================
   Usuarios SQL Server -- setup da aba VIEWS (rodar como sa, DEPOIS do acessos_sql_setup.sql)
   Junta tres scripts aplicados no servidor de origem em 13/11 e 16/11/2026, nesta ordem:
     PARTE 1 (13/11): view que le servidor vinculado vira "tabela + job" (V_xxx le a TB_xxx;
                      a original fica como V_xxx_ERP). Estrutura, procedures e o job.
     PARTE 2 (13/11): o converter aceita view de QUALQUER servidor vinculado.
     PARTE 3 (16/11): modelo AO VIVO -- view V_xxx_USUARIO para quem esta fora da lista do
                      servidor vinculado, sem tabela e sem job. E o modelo das liberacoes novas.
   Todas as partes sao idempotentes.
   ===================================================================================== */

/* ---------------- PARTE 1 ---------------- */
/* =====================================================================================
   19 - Qualquer view que le o ERP vira "tabela + job" com UM comando   13/11/2026
   Rodar UMA VEZ no SSMS do servidor como sa (cria a estrutura). Depois, para cada view:

       EXEC DBA_Monitor.dbo.p_view_erp_converter @banco = N'ZERP', @view = N'V_FATURAMENTO';

   O que o converter faz (mesmo esquema do script 18):
     V_xxx_ERP   = a view original, que le o ERP (so o job usa)
     TB_xxx      = foto da view, no mesmo banco e schema
     V_xxx       = SELECT da TB_xxx -> mesmo nome, quem tem leitura no banco consulta sem ERP
   e registra a view na lista que o job "_Views ERP -> tabelas (hora em hora)" recarrega de hora em hora, 06h-18h, seg-sex.

   Pela tela: Portal > Usuarios SQL Server > Views do ERP (libera por login, com auditoria).
   Desfazer uma view:  EXEC DBA_Monitor.dbo.p_view_erp_desfazer @banco = N'ZERP', @view = N'V_FATURAMENTO';
   Ver a situacao:     SELECT * FROM DBA_Monitor.dbo.view_erp_cache;
   ===================================================================================== */
USE DBA_Monitor;
GO
IF OBJECT_ID('dbo.view_erp_cache', 'U') IS NULL
CREATE TABLE dbo.view_erp_cache (
    banco         sysname       NOT NULL,
    esquema       sysname       NOT NULL DEFAULT N'dbo',
    view_nome     sysname       NOT NULL,
    ativo         bit           NOT NULL DEFAULT 1,
    criado_em     datetime2(0)  NOT NULL DEFAULT SYSDATETIME(),
    ultima_carga  datetime2(0)  NULL,
    linhas        int           NULL,
    segundos      int           NULL,
    erro          nvarchar(2000) NULL,
    CONSTRAINT PK_view_erp_cache PRIMARY KEY (banco, esquema, view_nome)
);
GO
-- auditoria (tela Usuarios SQL Server > Views do ERP): quem liberou, quem pediu, por que
IF COL_LENGTH('dbo.view_erp_cache', 'liberada_por') IS NULL ALTER TABLE dbo.view_erp_cache ADD liberada_por nvarchar(254) NULL;
IF COL_LENGTH('dbo.view_erp_cache', 'pedido_por')   IS NULL ALTER TABLE dbo.view_erp_cache ADD pedido_por nvarchar(200) NULL;
IF COL_LENGTH('dbo.view_erp_cache', 'motivo')       IS NULL ALTER TABLE dbo.view_erp_cache ADD motivo nvarchar(500) NULL;
GO
-- cada liberacao/retirada por login, conversao, recarga e desfazer (a tela grava)
IF OBJECT_ID('dbo.view_erp_acesso', 'U') IS NULL
CREATE TABLE dbo.view_erp_acesso (
    id          int IDENTITY(1,1) PRIMARY KEY,
    em          datetime2(0)   NOT NULL DEFAULT SYSDATETIME(),
    por         nvarchar(254)  NOT NULL,
    banco       sysname        NOT NULL,
    esquema     sysname        NOT NULL,
    view_nome   sysname        NOT NULL,
    login       sysname        NULL,
    acao        nvarchar(40)   NOT NULL,
    pedido_por  nvarchar(200)  NULL,
    motivo      nvarchar(500)  NULL
);
GO

/* Recarrega UMA view: le o ERP fora da transacao, troca o conteudo numa transacao curta.
   0 linhas do ERP = mantem a tabela (nao apaga dado por falha do ERP). */
CREATE OR ALTER PROCEDURE dbo.p_view_erp_recarregar @banco sysname, @esquema sysname = N'dbo', @view sysname
AS
BEGIN
    SET NOCOUNT ON; SET XACT_ABORT ON;
    -- Le o ERP como sa: quem chama (tela = svc_portal_iam, job = conta do Agent) pode estar fora
    -- da lista do ERP. O EXECUTE AS desfaz sozinho ao sair da procedure.
    EXECUTE AS LOGIN = 'sa';
    DECLARE @t0 datetime2 = SYSDATETIME(), @n int;
    DECLARE @src nvarchar(600) = QUOTENAME(@esquema) + N'.' + QUOTENAME(@view + N'_ERP');
    DECLARE @tb  nvarchar(600) = QUOTENAME(@esquema) + N'.' + QUOTENAME(N'TB_' + STUFF(@view, 1, CASE WHEN @view LIKE N'V[_]%' THEN 2 ELSE 0 END, N''));
    DECLARE @sql nvarchar(max) = N'
        SET XACT_ABORT ON;
        SELECT * INTO #novo FROM ' + @src + N';
        SET @n = @@ROWCOUNT;
        IF @n = 0 RETURN;
        IF OBJECT_ID(N''' + REPLACE(@tb, '''', '''''') + N''', ''U'') IS NULL
            SELECT * INTO ' + @tb + N' FROM #novo;
        ELSE
        BEGIN
            BEGIN TRAN;
                DELETE FROM ' + @tb + N' WITH (TABLOCKX);
                INSERT INTO ' + @tb + N' SELECT * FROM #novo;
            COMMIT;
        END';
    DECLARE @exec nvarchar(400) = QUOTENAME(@banco) + N'.sys.sp_executesql';
    BEGIN TRY
        EXEC @exec @sql, N'@n int OUTPUT', @n = @n OUTPUT;
        IF @n = 0 RAISERROR('ERP devolveu 0 linhas; tabela mantida.', 16, 1);
        UPDATE dbo.view_erp_cache SET ultima_carga = SYSDATETIME(), linhas = @n,
               segundos = DATEDIFF(SECOND, @t0, SYSDATETIME()), erro = NULL
         WHERE banco = @banco AND esquema = @esquema AND view_nome = @view;
    END TRY
    BEGIN CATCH
        IF @@TRANCOUNT > 0 ROLLBACK;
        UPDATE dbo.view_erp_cache SET erro = LEFT(CONVERT(nvarchar(30), SYSDATETIME(), 120) + N' ' + ERROR_MESSAGE(), 2000)
         WHERE banco = @banco AND esquema = @esquema AND view_nome = @view;
        THROW;
    END CATCH
END
GO

/* Converte uma view que le o ERP: guarda a original como V_xxx_ERP, primeira carga em TB_xxx,
   V_xxx passa a ler a tabela, e entra na lista do job. Idempotente. */
CREATE OR ALTER PROCEDURE dbo.p_view_erp_converter @banco sysname, @view sysname, @esquema sysname = N'dbo',
    @por nvarchar(254) = NULL, @pedido_por nvarchar(200) = NULL, @motivo nvarchar(500) = NULL
AS
BEGIN
    SET NOCOUNT ON;
    DECLARE @exec nvarchar(400) = QUOTENAME(@banco) + N'.sys.sp_executesql';
    DECLARE @obj nvarchar(600) = QUOTENAME(@esquema) + N'.' + QUOTENAME(@view);
    DECLARE @obj_erp nvarchar(600) = QUOTENAME(@esquema) + N'.' + QUOTENAME(@view + N'_ERP');
    DECLARE @tb nvarchar(600) = QUOTENAME(@esquema) + N'.' + QUOTENAME(N'TB_' + STUFF(@view, 1, CASE WHEN @view LIKE N'V[_]%' THEN 2 ELSE 0 END, N''));
    DECLARE @def nvarchar(max), @tem_erp int;

    EXEC @exec N'SELECT @d = OBJECT_DEFINITION(OBJECT_ID(@o)), @s = CASE WHEN OBJECT_ID(@os, ''V'') IS NULL THEN 0 ELSE 1 END',
         N'@o nvarchar(600), @os nvarchar(600), @d nvarchar(max) OUTPUT, @s int OUTPUT',
         @o = @obj, @os = @obj_erp, @d = @def OUTPUT, @s = @tem_erp OUTPUT;
    IF @def IS NULL BEGIN RAISERROR('View %s nao encontrada em %s.', 16, 1, @view, @banco); RETURN; END;

    -- 1) copia a original como V_xxx_ERP (so se ainda le o ERP e a copia nao existe)
    IF @tem_erp = 0
    BEGIN
        IF @def NOT LIKE N'%OPENQUERY%' AND @def NOT LIKE N'%[[]ERP]%' AND @def NOT LIKE N'%ERP_QAS%' AND @def NOT LIKE N'%ERP_DEV%'
        BEGIN RAISERROR('A view %s nao parece ler o ERP; nada feito.', 16, 1, @view); RETURN; END;
        DECLARE @p int = CHARINDEX(@view, @def, PATINDEX(N'%CREATE%VIEW%', @def));   -- 1a ocorrencia depois do CREATE VIEW = o cabecalho
        IF @p = 0 BEGIN RAISERROR('Cabecalho da view nao encontrado.', 16, 1); RETURN; END;
        SET @def = STUFF(@def, @p, LEN(@view), @view + N'_ERP');
        EXEC @exec @def;
    END

    -- 2) registra e faz a primeira carga
    IF NOT EXISTS (SELECT 1 FROM dbo.view_erp_cache WHERE banco = @banco AND esquema = @esquema AND view_nome = @view)
        INSERT dbo.view_erp_cache (banco, esquema, view_nome) VALUES (@banco, @esquema, @view);
    UPDATE dbo.view_erp_cache SET ativo = 1,
           liberada_por = COALESCE(@por, liberada_por, SUSER_SNAME()),
           pedido_por = COALESCE(@pedido_por, pedido_por), motivo = COALESCE(@motivo, motivo)
     WHERE banco = @banco AND esquema = @esquema AND view_nome = @view;
    EXEC dbo.p_view_erp_recarregar @banco = @banco, @esquema = @esquema, @view = @view;

    -- 3) a view de sempre passa a ler a tabela
    DECLARE @alter nvarchar(max) = N'CREATE OR ALTER VIEW ' + @obj + N' AS SELECT * FROM ' + @tb + N';';
    EXEC @exec @alter;

    SELECT banco, esquema, view_nome, ultima_carga, linhas, segundos, erro
      FROM dbo.view_erp_cache WHERE banco = @banco AND esquema = @esquema AND view_nome = @view;
END
GO

/* Desfaz: V_xxx volta a ser a original (le o ERP) e sai da lista. TB_xxx e V_xxx_ERP ficam. */
CREATE OR ALTER PROCEDURE dbo.p_view_erp_desfazer @banco sysname, @view sysname, @esquema sysname = N'dbo'
AS
BEGIN
    SET NOCOUNT ON;
    DECLARE @exec nvarchar(400) = QUOTENAME(@banco) + N'.sys.sp_executesql';
    DECLARE @obj_erp nvarchar(600) = QUOTENAME(@esquema) + N'.' + QUOTENAME(@view + N'_ERP');
    DECLARE @def nvarchar(max);
    EXEC @exec N'SELECT @d = OBJECT_DEFINITION(OBJECT_ID(@o))', N'@o nvarchar(600), @d nvarchar(max) OUTPUT', @o = @obj_erp, @d = @def OUTPUT;
    IF @def IS NULL BEGIN RAISERROR('Nao existe %s_ERP; nada a desfazer.', 16, 1, @view); RETURN; END;
    SET @def = STUFF(@def, PATINDEX(N'%CREATE%', @def), 6, N'ALTER');
    SET @def = STUFF(@def, CHARINDEX(@view + N'_ERP', @def), LEN(@view) + 4, @view);
    EXEC @exec @def;
    UPDATE dbo.view_erp_cache SET ativo = 0 WHERE banco = @banco AND esquema = @esquema AND view_nome = @view;
END
GO

/* O job: recarrega todas as ativas; uma que falhar nao para as outras (erro fica na tabela). */
CREATE OR ALTER PROCEDURE dbo.p_view_erp_recarregar_todas
AS
BEGIN
    SET NOCOUNT ON;
    DECLARE @b sysname, @e sysname, @v sysname, @falhas int = 0;
    DECLARE c CURSOR LOCAL FAST_FORWARD FOR SELECT banco, esquema, view_nome FROM dbo.view_erp_cache WHERE ativo = 1 ORDER BY banco, view_nome;
    OPEN c; FETCH NEXT FROM c INTO @b, @e, @v;
    WHILE @@FETCH_STATUS = 0
    BEGIN
        BEGIN TRY EXEC dbo.p_view_erp_recarregar @banco = @b, @esquema = @e, @view = @v; END TRY
        BEGIN CATCH SET @falhas += 1; END CATCH
        FETCH NEXT FROM c INTO @b, @e, @v;
    END
    CLOSE c; DEALLOCATE c;
    IF @falhas > 0 RAISERROR('%d view(s) falharam; ver DBA_Monitor.dbo.view_erp_cache.erro', 16, 1, @falhas);
END
GO

USE msdb;
GO
IF NOT EXISTS (SELECT 1 FROM msdb.dbo.sysjobs WHERE name = N'_Views ERP -> tabelas (hora em hora)')
BEGIN
    DECLARE @job uniqueidentifier;
    EXEC msdb.dbo.sp_add_job @job_name = N'_Views ERP -> tabelas (hora em hora)', @owner_login_name = N'sa',
         @description = N'Recarrega as tabelas das views de ERP listadas em DBA_Monitor.dbo.view_erp_cache. Script 19, 13/11/2026.',
         @job_id = @job OUTPUT;
    EXEC msdb.dbo.sp_add_jobstep @job_id = @job, @step_name = N'Recarregar todas', @subsystem = N'TSQL',
         @database_name = N'DBA_Monitor', @retry_attempts = 1, @retry_interval = 5,
         @command = N'EXECUTE AS LOGIN = ''sa'';
EXEC dbo.p_view_erp_recarregar_todas;
REVERT;';
    EXEC msdb.dbo.sp_add_jobschedule @job_id = @job, @name = N'Hora em hora 06h-18h seg-sex',
         @freq_type = 8, @freq_interval = 62, @freq_recurrence_factor = 1,   -- semanal, seg a sex
         @freq_subday_type = 8, @freq_subday_interval = 1,
         @active_start_time = 60000, @active_end_time = 180000;
    EXEC msdb.dbo.sp_add_jobserver @job_id = @job;
END
GO

SELECT * FROM DBA_Monitor.dbo.view_erp_cache;

/* ---------------- PARTE 2 ---------------- */
/* =====================================================================================
   20 - Views de QUALQUER servidor vinculado (nao so ERP)   13/11/2026
   Rodar no SSMS do servidor como sa, DEPOIS do 19. Pode rodar de novo.

   O 19 so convertia view que lesse ERP/ERP_QAS/ERP_DEV. Pedido do Kevin: o mesmo para SRV_RM
   (RM), SRV_BANCO, SRV_EGA, SRV_WEB, SRV_CHAMADOS... ("faco uma view para a pessoa e ela consulta a view").
   Muda so a conferencia do p_view_erp_converter: aceita a view que use OPENQUERY ou o nome
   de qualquer servidor vinculado (4 partes: SERVIDOR.banco.esquema.tabela ou [SERVIDOR].x).
   O resto e igual: a copia original fica como V_xxx_ERP (o sufixo ficou do primeiro uso;
   vale para qualquer servidor), a TB_xxx e recarregada como sa pelo job de hora em hora.
   ===================================================================================== */
USE DBA_Monitor;
GO
CREATE OR ALTER PROCEDURE dbo.p_view_erp_converter @banco sysname, @view sysname, @esquema sysname = N'dbo',
    @por nvarchar(254) = NULL, @pedido_por nvarchar(200) = NULL, @motivo nvarchar(500) = NULL
AS
BEGIN
    SET NOCOUNT ON;
    DECLARE @exec nvarchar(400) = QUOTENAME(@banco) + N'.sys.sp_executesql';
    DECLARE @obj nvarchar(600) = QUOTENAME(@esquema) + N'.' + QUOTENAME(@view);
    DECLARE @obj_erp nvarchar(600) = QUOTENAME(@esquema) + N'.' + QUOTENAME(@view + N'_ERP');
    DECLARE @tb nvarchar(600) = QUOTENAME(@esquema) + N'.' + QUOTENAME(N'TB_' + STUFF(@view, 1, CASE WHEN @view LIKE N'V[_]%' THEN 2 ELSE 0 END, N''));
    DECLARE @def nvarchar(max), @tem_erp int;

    EXEC @exec N'SELECT @d = OBJECT_DEFINITION(OBJECT_ID(@o)), @s = CASE WHEN OBJECT_ID(@os, ''V'') IS NULL THEN 0 ELSE 1 END',
         N'@o nvarchar(600), @os nvarchar(600), @d nvarchar(max) OUTPUT, @s int OUTPUT',
         @o = @obj, @os = @obj_erp, @d = @def OUTPUT, @s = @tem_erp OUTPUT;
    IF @def IS NULL BEGIN RAISERROR('View %s nao encontrada em %s.', 16, 1, @view, @banco); RETURN; END;

    -- 1) copia a original como V_xxx_ERP (so se ainda le um servidor vinculado e a copia nao existe)
    IF @tem_erp = 0
    BEGIN
        -- sem espacos, tabs e quebras: "OPENQUERY ( ERP ," e "SRV_RM . CORPORERM" tambem contam
        DECLARE @d2 nvarchar(max) = UPPER(REPLACE(REPLACE(REPLACE(REPLACE(@def, N' ', N''), CHAR(9), N''), CHAR(13), N''), CHAR(10), N''));
        IF CHARINDEX(N'OPENQUERY(', @d2) = 0
           AND NOT EXISTS (SELECT 1 FROM sys.servers s
                           WHERE s.is_linked = 1
                             AND (CHARINDEX(N'[' + UPPER(REPLACE(s.name, N' ', N'')) + N'].', @d2) > 0
                               OR CHARINDEX(UPPER(REPLACE(s.name, N' ', N'')) + N'.', @d2) > 0))
        BEGIN RAISERROR('A view %s nao parece ler um servidor vinculado; nada feito.', 16, 1, @view); RETURN; END;
        DECLARE @p int = CHARINDEX(@view, @def, PATINDEX(N'%CREATE%VIEW%', @def));   -- 1a ocorrencia depois do CREATE VIEW = o cabecalho
        IF @p = 0 BEGIN RAISERROR('Cabecalho da view nao encontrado.', 16, 1); RETURN; END;
        SET @def = STUFF(@def, @p, LEN(@view), @view + N'_ERP');
        EXEC @exec @def;
    END

    -- 2) registra e faz a primeira carga
    IF NOT EXISTS (SELECT 1 FROM dbo.view_erp_cache WHERE banco = @banco AND esquema = @esquema AND view_nome = @view)
        INSERT dbo.view_erp_cache (banco, esquema, view_nome) VALUES (@banco, @esquema, @view);
    UPDATE dbo.view_erp_cache SET ativo = 1,
           liberada_por = COALESCE(@por, liberada_por, SUSER_SNAME()),
           pedido_por = COALESCE(@pedido_por, pedido_por), motivo = COALESCE(@motivo, motivo)
     WHERE banco = @banco AND esquema = @esquema AND view_nome = @view;
    EXEC dbo.p_view_erp_recarregar @banco = @banco, @esquema = @esquema, @view = @view;

    -- 3) a view de sempre passa a ler a tabela
    DECLARE @alter nvarchar(max) = N'CREATE OR ALTER VIEW ' + @obj + N' AS SELECT * FROM ' + @tb + N';';
    EXEC @exec @alter;

    SELECT banco, esquema, view_nome, ultima_carga, linhas, segundos, erro
      FROM dbo.view_erp_cache WHERE banco = @banco AND esquema = @esquema AND view_nome = @view;
END
GO
PRINT 'p_view_erp_converter: aceita view de qualquer servidor vinculado.';

/* ---------------- PARTE 3 ---------------- */
/* 30 - 16/11/2026 - Views "_USUARIO": quem esta FORA da lista de um servidor vinculado consulta a view AO VIVO,
   sem tabela-foto e sem job (pedido do Kevin: nao inflar o servidor e nao dar acesso ao ERP).

   Como funciona (testado em 16/11 com login real fora da lista):

     usuario -> [banco].[esquema].[V_x_USUARIO]
                  = SELECT * FROM OPENQUERY([LOOP_VIEWS], 'EXEC VIEWS_DB.dbo.p_usuario_... WITH RESULT SETS ((colunas))')
             -> LOOP_VIEWS: servidor vinculado que aponta para o proprio servidor; troca o usuario pelo login de
                servico svc_view_loop, que so tem EXECUTE nessas procedures
             -> VIEWS_DB.dbo.p_usuario_...  WITH EXECUTE AS OWNER (sa, que esta na lista dos servidores vinculados):
                SELECT * FROM [banco].[esquema].[V_x]   (a view ORIGINAL, que nao e alterada)

   Armadilhas que o teste mostrou (nao mexer sem testar):
     - o SELECT dentro da procedure tem de ser SQL DINAMICO: estatico compila com o login de quem chama (erro 7416);
     - o banco das procedures (VIEWS_DB) precisa de TRUSTWORTHY ON, senao erro 15274;
     - LOOP_VIEWS sem @provstr e sem mapeamento padrao; "usar o proprio login" nao vale para quem nao e sysadmin;
     - quem CRIA a view precisa de mapeamento no LOOP_VIEWS (por isso o CREATE roda como sa);
     - a senha do svc_view_loop ninguem conhece: a p_view_usuario_sincronizar gera outra e refaz os mapeamentos
       toda vez que a lista de logins muda.

   O controle e por GRANT SELECT na view _USUARIO (a tela Usuarios SQL do Portal faz). Pelo LOOP_VIEWS um login
   mapeado alcanca qualquer procedure p_usuario_*: tratar o conjunto das views _USUARIO como um grupo so.

   Rodar como sa. Idempotente.
*/
USE [master];
GO
-- Infra: login do salto, banco das procedures, servidor vinculado de retorno
IF SUSER_ID('svc_view_loop') IS NULL
BEGIN
    DECLARE @s nvarchar(400) = N'CREATE LOGIN [svc_view_loop] WITH PASSWORD = ''Lv!' + CONVERT(varchar(64), CRYPT_GEN_RANDOM(32), 2)
                             + N'a'', CHECK_POLICY = OFF, DEFAULT_DATABASE = [VIEWS_DB];';
    EXEC (@s);
END
GO
ALTER DATABASE [VIEWS_DB] SET TRUSTWORTHY ON;
GO
IF NOT EXISTS (SELECT 1 FROM sys.servers WHERE name = N'LOOP_VIEWS')
BEGIN
    EXEC sp_addlinkedserver @server = N'LOOP_VIEWS', @srvproduct = N'', @provider = N'SQLNCLI11', @datasrc = N'10.0.0.10';
    EXEC sp_droplinkedsrvlogin N'LOOP_VIEWS', NULL;      -- sem mapeamento padrao: so entra quem a sincronizar mapear
END
EXEC sp_serveroption N'LOOP_VIEWS', N'query timeout', N'1800';
GO
USE [VIEWS_DB];
GO
IF USER_ID('svc_view_loop') IS NULL CREATE USER [svc_view_loop] FOR LOGIN [svc_view_loop];
GO
USE [DBA_Monitor];
GO
IF OBJECT_ID('dbo.view_usuario', 'U') IS NULL
    CREATE TABLE dbo.view_usuario (
        banco sysname NOT NULL, esquema sysname NOT NULL, view_nome sysname NOT NULL,
        view_usuario sysname NOT NULL, proc_nome sysname NOT NULL,
        criado_em datetime2(0) NOT NULL CONSTRAINT DF_view_usuario_em DEFAULT SYSDATETIME(),
        criado_por nvarchar(254) NULL, pedido_por nvarchar(200) NULL, motivo nvarchar(500) NULL,
        CONSTRAINT PK_view_usuario PRIMARY KEY (banco, esquema, view_nome));
GO

/* Deixa no LOOP_VIEWS exatamente: sa + todo login com GRANT SELECT em alguma view _USUARIO registrada.
   Se a lista mudou (ou @forcar = 1): troca a senha do svc_view_loop e refaz todos os mapeamentos. */
CREATE OR ALTER PROCEDURE dbo.p_view_usuario_sincronizar @forcar bit = 0
AS
BEGIN
    SET NOCOUNT ON;
    DECLARE @r int;
    EXEC @r = sp_getapplock @Resource = N'view_usuario_sincronizar', @LockMode = N'Exclusive', @LockOwner = N'Session', @LockTimeout = 30000;
    IF @r < 0 BEGIN RAISERROR('Outra sincronizacao do LOOP_VIEWS esta em andamento.', 16, 1); RETURN; END;
    BEGIN TRY
        CREATE TABLE #quer (login sysname NOT NULL);
        INSERT #quer VALUES (N'sa');
        DECLARE @b sysname, @e sysname, @vu sysname, @sql nvarchar(max), @o nvarchar(600);
        DECLARE c CURSOR LOCAL FAST_FORWARD FOR SELECT banco, esquema, view_usuario FROM dbo.view_usuario;
        OPEN c; FETCH NEXT FROM c INTO @b, @e, @vu;
        WHILE @@FETCH_STATUS = 0
        BEGIN
            IF DATABASEPROPERTYEX(@b, 'Status') = 'ONLINE'
            BEGIN
                SET @o = QUOTENAME(@b) + N'.' + QUOTENAME(@e) + N'.' + QUOTENAME(@vu);
                SET @sql = N'SELECT DISTINCT sp.name FROM ' + QUOTENAME(@b) + N'.sys.database_permissions p
                             JOIN ' + QUOTENAME(@b) + N'.sys.database_principals u ON u.principal_id = p.grantee_principal_id
                             JOIN sys.server_principals sp ON sp.sid = u.sid
                             WHERE p.class = 1 AND p.permission_name = ''SELECT'' AND p.state IN (''G'', ''W'') AND p.major_id = OBJECT_ID(@o)';
                INSERT #quer (login) EXEC sys.sp_executesql @sql, N'@o nvarchar(600)', @o = @o;
            END
            FETCH NEXT FROM c INTO @b, @e, @vu;
        END
        CLOSE c; DEALLOCATE c;

        CREATE TABLE #tem (login sysname NOT NULL);
        INSERT #tem SELECT sp.name FROM sys.linked_logins ll JOIN sys.servers s ON s.server_id = ll.server_id
                    JOIN sys.server_principals sp ON sp.principal_id = ll.local_principal_id
                    WHERE s.name = N'LOOP_VIEWS' AND ll.local_principal_id <> 0;

        IF @forcar = 1
           OR EXISTS (SELECT login FROM #quer EXCEPT SELECT login FROM #tem)
           OR EXISTS (SELECT login FROM #tem EXCEPT SELECT login FROM #quer)
        BEGIN
            DECLARE @senha nvarchar(100) = N'Lv!' + CONVERT(varchar(64), CRYPT_GEN_RANDOM(32), 2) + N'a';
            SET @sql = N'ALTER LOGIN [svc_view_loop] WITH PASSWORD = ''' + @senha + N''';';
            EXEC (@sql);
            DECLARE @l sysname;
            DECLARE t CURSOR LOCAL FAST_FORWARD FOR SELECT login FROM #tem;
            OPEN t; FETCH NEXT FROM t INTO @l;
            WHILE @@FETCH_STATUS = 0 BEGIN EXEC sp_droplinkedsrvlogin N'LOOP_VIEWS', @l; FETCH NEXT FROM t INTO @l; END
            CLOSE t; DEALLOCATE t;
            DECLARE q CURSOR LOCAL FAST_FORWARD FOR SELECT DISTINCT login FROM #quer;
            OPEN q; FETCH NEXT FROM q INTO @l;
            WHILE @@FETCH_STATUS = 0
            BEGIN
                EXEC sp_addlinkedsrvlogin @rmtsrvname = N'LOOP_VIEWS', @useself = N'FALSE', @locallogin = @l,
                                          @rmtuser = N'svc_view_loop', @rmtpassword = @senha;
                FETCH NEXT FROM q INTO @l;
            END
            CLOSE q; DEALLOCATE q;
        END
        EXEC sp_releaseapplock @Resource = N'view_usuario_sincronizar', @LockOwner = N'Session';
    END TRY
    BEGIN CATCH
        EXEC sp_releaseapplock @Resource = N'view_usuario_sincronizar', @LockOwner = N'Session';
        THROW;
    END CATCH
END
GO

/* Cria (ou recria) a procedure no VIEWS_DB e a view [V_x_USUARIO] ao lado da original. A original nao e alterada. */
CREATE OR ALTER PROCEDURE dbo.p_view_usuario_criar @banco sysname, @view sysname, @esquema sysname = N'dbo',
    @por nvarchar(254) = NULL, @pedido_por nvarchar(200) = NULL, @motivo nvarchar(500) = NULL
AS
BEGIN
    SET NOCOUNT ON;
    DECLARE @exec nvarchar(400) = QUOTENAME(@banco) + N'.sys.sp_executesql';
    DECLARE @orig nvarchar(600) = QUOTENAME(@banco) + N'.' + QUOTENAME(@esquema) + N'.' + QUOTENAME(@view);
    DECLARE @vu sysname = @view + N'_USUARIO';
    IF OBJECT_ID(@orig, 'V') IS NULL BEGIN RAISERROR('View %s nao encontrada.', 16, 1, @orig); RETURN; END;
    IF LEN(@view) > 120 BEGIN RAISERROR('Nome da view grande demais para ganhar o sufixo _USUARIO.', 16, 1); RETURN; END;
    IF OBJECT_ID(QUOTENAME(@banco) + N'.' + QUOTENAME(@esquema) + N'.' + QUOTENAME(@vu)) IS NOT NULL
       AND NOT EXISTS (SELECT 1 FROM dbo.view_usuario WHERE banco = @banco AND esquema = @esquema AND view_nome = @view)
    BEGIN RAISERROR('Ja existe um objeto %s que nao foi criado por esta rotina.', 16, 1, @vu); RETURN; END;

    -- nome da procedure: p_usuario_<banco>_<esquema>_<view>, so letras/numeros/_ (com hash se passar do limite)
    DECLARE @pn nvarchar(400) = N'p_usuario_' + @banco + N'_' + @esquema + N'_' + @view, @i int = 1;
    WHILE @i <= LEN(@pn)
    BEGIN
        IF SUBSTRING(@pn, @i, 1) NOT LIKE N'[A-Za-z0-9_]' SET @pn = STUFF(@pn, @i, 1, N'_');
        SET @i += 1;
    END
    IF LEN(@pn) > 120 SET @pn = LEFT(@pn, 100) + N'_' + CONVERT(varchar(16), HASHBYTES('MD5', @orig), 2);

    -- colunas e tipos da view original
    DECLARE @sel nvarchar(max) = N'SELECT * FROM ' + @orig, @cols nvarchar(max), @erro nvarchar(2000);
    SELECT @erro = MAX(error_message) FROM sys.dm_exec_describe_first_result_set(@sel, NULL, 0);
    IF @erro IS NOT NULL BEGIN RAISERROR('Nao consegui ler as colunas de %s: %s', 16, 1, @orig, @erro); RETURN; END;
    IF EXISTS (SELECT 1 FROM sys.dm_exec_describe_first_result_set(@sel, NULL, 0) WHERE is_hidden = 0 AND name IS NULL)
    BEGIN RAISERROR('A view %s tem coluna sem nome.', 16, 1, @orig); RETURN; END;
    SELECT @cols = STRING_AGG(CAST(QUOTENAME(name) + N' ' + system_type_name AS nvarchar(max)), N', ') WITHIN GROUP (ORDER BY column_ordinal)
    FROM sys.dm_exec_describe_first_result_set(@sel, NULL, 0) WHERE is_hidden = 0;

    DECLARE @dentro nvarchar(max) = N'EXEC VIEWS_DB.dbo.' + QUOTENAME(@pn) + N' WITH RESULT SETS ((' + @cols + N'))';
    IF LEN(@dentro) > 7900
    BEGIN RAISERROR('A view %s tem colunas demais para este modelo (limite de 8 mil caracteres do OPENQUERY).', 16, 1, @orig); RETURN; END;

    DECLARE @sql nvarchar(max) = N'CREATE OR ALTER PROCEDURE dbo.' + QUOTENAME(@pn) + N' WITH EXECUTE AS OWNER AS
BEGIN
    SET NOCOUNT ON;
    /* Gerada por DBA_Monitor.dbo.p_view_usuario_criar. SQL dinamico de proposito: so compila depois da troca de login. */
    EXEC sys.sp_executesql N''' + REPLACE(@sel, N'''', N'''''') + N''';
END';
    EXEC VIEWS_DB.sys.sp_executesql @sql;
    SET @sql = N'GRANT EXECUTE ON dbo.' + QUOTENAME(@pn) + N' TO [svc_view_loop];';
    EXEC VIEWS_DB.sys.sp_executesql @sql;

    SET @sql = N'CREATE OR ALTER VIEW ' + QUOTENAME(@esquema) + N'.' + QUOTENAME(@vu) + N' AS
/* Gerada por DBA_Monitor.dbo.p_view_usuario_criar: mesma consulta de ' + REPLACE(@orig, N'*/', N'') + N', ao vivo, para quem nao
   esta na lista do servidor vinculado. Nao editar: recrie pela tela Usuarios SQL do Portal. */
SELECT * FROM OPENQUERY([LOOP_VIEWS], ''' + REPLACE(@dentro, N'''', N'''''') + N''')';
    BEGIN TRY
        EXECUTE AS LOGIN = 'sa';        -- quem cria a view precisa estar mapeado no LOOP_VIEWS
        EXEC @exec @sql;
        REVERT;
    END TRY
    BEGIN CATCH
        IF SUSER_SNAME() <> ORIGINAL_LOGIN() REVERT;
        THROW;
    END CATCH

    IF EXISTS (SELECT 1 FROM dbo.view_usuario WHERE banco = @banco AND esquema = @esquema AND view_nome = @view)
        UPDATE dbo.view_usuario SET view_usuario = @vu, proc_nome = @pn WHERE banco = @banco AND esquema = @esquema AND view_nome = @view;
    ELSE
        INSERT dbo.view_usuario (banco, esquema, view_nome, view_usuario, proc_nome, criado_por, pedido_por, motivo)
        VALUES (@banco, @esquema, @view, @vu, @pn, @por, @pedido_por, @motivo);
END
GO

/* Remove a view _USUARIO e a procedure. A original continua como sempre foi. */
CREATE OR ALTER PROCEDURE dbo.p_view_usuario_remover @banco sysname, @view sysname, @esquema sysname = N'dbo'
AS
BEGIN
    SET NOCOUNT ON;
    DECLARE @vu sysname, @pn sysname, @sql nvarchar(max), @exec nvarchar(400) = QUOTENAME(@banco) + N'.sys.sp_executesql';
    SELECT @vu = view_usuario, @pn = proc_nome FROM dbo.view_usuario WHERE banco = @banco AND esquema = @esquema AND view_nome = @view;
    IF @vu IS NULL BEGIN RAISERROR('%s nao tem view _USUARIO registrada.', 16, 1, @view); RETURN; END;
    SET @sql = N'DROP VIEW IF EXISTS ' + QUOTENAME(@esquema) + N'.' + QUOTENAME(@vu) + N';';
    EXEC @exec @sql;
    SET @sql = N'DROP PROCEDURE IF EXISTS dbo.' + QUOTENAME(@pn) + N';';
    EXEC VIEWS_DB.sys.sp_executesql @sql;
    DELETE dbo.view_usuario WHERE banco = @banco AND esquema = @esquema AND view_nome = @view;
    EXEC dbo.p_view_usuario_sincronizar;
END
GO
