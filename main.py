import logging
import time

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from starlette.middleware.sessions import SessionMiddleware

import app.models  # noqa: F401 — garante que todo model é conhecido por Base.metadata
from app.core.config import APP_NAME, STATIC_DIR, settings
from app.core.contexto import GabineteNaoSelecionado, GabineteVencido, NaoAutenticado, SemPermissao
from app.core.database import Base, SessionLocal, engine
from app.services.migration_service import MigrationService

from app.modules.agenda.controller import router as agenda_router
from app.modules.ajuda.controller import router as ajuda_router
from app.modules.assinatura.controller import router as assinatura_router
from app.modules.auth.controller import router as auth_router
from app.modules.cadastro.controller import router as cadastro_router
from app.modules.cidadao.controller import router as cidadao_router
from app.modules.configuracoes.controller import router as configuracoes_router
from app.modules.dashboard.controller import router as dashboard_router
from app.modules.demandas.controller import router as demandas_router
from app.modules.eleitores.controller import router as eleitores_router
from app.modules.gabinete.controller import router as gabinete_router
from app.modules.jobs.controller import router as jobs_router
from app.modules.perfil.controller import router as perfil_router
from app.modules.relatorios.controller import router as relatorios_router
from app.modules.superadmin.controller import router as superadmin_router
from app.modules.superadmin.usuarios_controller import router as superadmin_usuarios_router
from app.modules.usuarios.controller import router as usuarios_router
from app.modules.webhooks.controller import router as webhooks_router

logger = logging.getLogger(__name__)

# Interrompe o boot fora de ambiente=local se a SECRET_KEY ainda for o valor
# de desenvolvimento, ou se o banco ainda for o SQLite padrão — ver
# docstrings de exigir_secret_key_segura()/exigir_banco_gerenciado_fora_de_local().
# A checagem restante (DEBUG) continua só como aviso.
settings.exigir_secret_key_segura()
settings.exigir_banco_gerenciado_fora_de_local()
for aviso in settings.validar_producao():
    logger.warning(aviso)

# Evolução de schema em homologação/produção é responsabilidade exclusiva do
# Alembic (`alembic upgrade head`, executado no deploy, antes de subir a
# aplicação) — combinado explicitamente na Fase 1: produção nunca depende de
# create_all()/ALTER TABLE automático disparado pelo main.py. Esses métodos
# só rodam para o banco SQLite local (instalação desktop de sempre), onde
# nunca existiu um passo de deploy separado e o boot sempre foi o único
# lugar em que o schema se atualiza.
if settings.is_sqlite:
    Base.metadata.create_all(bind=engine)
    MigrationService.atualizar_schema_eleitores()
    MigrationService.atualizar_schema_demandas()
    MigrationService.adicionar_data_solicitacao_demandas()
    MigrationService.relaxar_eleitor_obrigatorio_demandas()
    MigrationService.adicionar_gabinete_id()
    MigrationService.atualizar_schema_agenda()
    MigrationService.semear_categorias_padrao()
    MigrationService.vincular_categoria_id_demandas()
    MigrationService.semear_categorias_atendimento_historico()
    MigrationService.semear_categorias_demandas_reais()
    MigrationService.adicionar_controle_assinatura()
    MigrationService.adicionar_integracao_asaas()
    MigrationService.adicionar_personalizacao_dashboard()
    MigrationService.adicionar_google_calendar()
    MigrationService.adicionar_mensagens_whatsapp_personalizadas()
    MigrationService.adicionar_tamanho_cards_dashboard()
    MigrationService.garantir_gabinete_padrao_local()

# debug=True liga páginas de erro do Starlette com traceback completo (e
# variáveis locais) direto no navegador — nunca aceitável fora de
# desenvolvimento local. `and settings.ambiente == "local"` é uma segunda
# trava independente do valor de DEBUG no ambiente: mesmo que alguém
# configure DEBUG=true por engano em homologação/produção, isso sozinho não
# liga o traceback público.
app = FastAPI(title=APP_NAME, debug=settings.debug and settings.ambiente == "local")

# Sessão assinada (itsdangerous) via cookie — guarda só usuario_id/gabinete_id,
# nunca dado sensível nem perfil (perfil é sempre revalidado no banco a cada
# requisição, ver app/core/contexto.py). SameSite=lax é a defesa contra CSRF
# adotada: como o app é 100% servido pelo próprio backend (sem formulário de
# terceiro submetendo para o SIGAB) e toda ação que muda estado usa POST,
# Lax já elimina o CSRF na prática — um cookie Lax nunca acompanha POST
# cross-site, só navegação de topo via GET/link, que neste app nunca muda
# estado sozinha. Era SameSite=strict até a integração com o Google Agenda
# expor o custo real desse modo: o redirecionamento final do OAuth do
# Google (GET cross-site, de accounts.google.com para o nosso callback) não
# carregava o cookie de sessão sob Strict, e o ADMIN caía de volta no
# /login sem a conta ficar vinculada — Lax resolve isso sem abrir mão da
# proteção contra CSRF.
app.add_middleware(
    SessionMiddleware,
    secret_key=settings.secret_key,
    session_cookie="sigab_session",
    max_age=settings.sessao_max_idade_segundos,
    same_site="lax",
    https_only=settings.cookie_secure,
)


@app.exception_handler(NaoAutenticado)
async def _redirecionar_login(request: Request, exc: NaoAutenticado):
    return RedirectResponse("/login", status_code=303)


@app.exception_handler(GabineteNaoSelecionado)
async def _redirecionar_selecionar_gabinete(request: Request, exc: GabineteNaoSelecionado):
    return RedirectResponse("/selecionar-gabinete", status_code=303)


@app.exception_handler(GabineteVencido)
async def _redirecionar_assinatura(request: Request, exc: GabineteVencido):
    return RedirectResponse("/assinatura", status_code=303)


@app.exception_handler(SemPermissao)
async def _sem_permissao(request: Request, exc: SemPermissao):
    from fastapi.templating import Jinja2Templates

    from app.core.config import TEMPLATES_DIR

    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
    return templates.TemplateResponse(
        request=request,
        name="auth/sem_permissao.html",
        context={"titulo": "Acesso não permitido"},
        status_code=403,
    )


# Usado só pelo build standalone (launcher/conecta360_standalone.py) para
# encerrar o servidor automaticamente quando nenhuma aba do navegador está
# mais aberta. Em desenvolvimento (uvicorn main:app) esse estado existe mas
# não é lido por ninguém — não altera nenhum comportamento existente.
app.state.ultimo_heartbeat = time.time()


@app.post("/_heartbeat")
def heartbeat() -> dict:
    app.state.ultimo_heartbeat = time.time()
    return {"ok": True}


@app.get("/health")
def health() -> JSONResponse:
    """Liveness check para orquestração de deploy (Render ou similar) — não
    exige autenticação de propósito, é chamado pela infraestrutura, não por
    um usuário logado. Só confirma que o processo FastAPI está de pé —
    NUNCA abre conexão com o banco (ver /ready para isso). Motivo: o
    Render usa este caminho como healthCheckPath e bate nele com frequência
    maior que os 5 minutos de ociosidade que fariam o compute do Neon
    escalar a zero — consultar o banco aqui mantinha o Neon artificialmente
    sempre ativo (auditoria de consumo de CU-h, set/2026). Nunca retorna
    nada além de "ok": nunca DATABASE_URL, hostname, SECRET_KEY ou stack
    trace."""
    return JSONResponse({"status": "ok"})


@app.get("/ready")
def ready() -> JSONResponse:
    """Readiness check — prova que a aplicação consegue de fato consultar
    o banco, não só que o processo está de pé (mesma verificação que
    /health fazia antes da separação liveness/readiness acima). Uso
    manual/diagnóstico ou por uma orquestração que precise saber se o
    banco está acessível — não é o healthCheckPath do Render, de
    propósito: bater aqui periodicamente reintroduziria o mesmo problema
    de manter o Neon sempre ativo que motivou a separação. Nunca retorna
    nada além de "ok"/"erro", mesmo quando o banco está fora do ar."""
    try:
        with SessionLocal() as db:
            db.execute(text("SELECT 1"))
    except Exception:
        logger.exception("Readiness check: banco de dados inacessível.")
        return JSONResponse({"status": "erro"}, status_code=503)
    return JSONResponse({"status": "ok"})


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

app.include_router(auth_router)
app.include_router(cadastro_router)
app.include_router(assinatura_router)
app.include_router(dashboard_router)
app.include_router(eleitores_router)
app.include_router(demandas_router)
app.include_router(agenda_router)
app.include_router(relatorios_router)
app.include_router(configuracoes_router)
app.include_router(usuarios_router)
app.include_router(gabinete_router)
app.include_router(perfil_router)
app.include_router(superadmin_router)
app.include_router(superadmin_usuarios_router)
app.include_router(jobs_router)
app.include_router(cidadao_router)
app.include_router(webhooks_router)
app.include_router(ajuda_router)
