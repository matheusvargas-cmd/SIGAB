import json
import secrets
from types import SimpleNamespace

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.core.config import TEMPLATES_DIR, settings
from app.core.contexto import ContextoSessao, exigir_perfil, obter_contexto_atual
from app.core.database import get_db
from app.core.flash import codificar_flash, decodificar_flash
from app.services.gabinete_service import (
    CARDS_COM_TAMANHO_AJUSTAVEL,
    CARDS_DASHBOARD,
    TAMANHO_CARDS_PADRAO,
    TAMANHOS_CARDS_OPCOES,
    GabineteService,
)
from app.services.google_calendar_service import (
    GoogleCalendarError,
    GoogleCalendarNaoConfiguradoError,
    GoogleCalendarService,
)
from app.services.qrcode_service import QrCodeService
from app.services.whatsapp_link_service import WhatsappLinkService

router = APIRouter(prefix="/configuracoes/gabinete", tags=["Cadastros"])
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

# Editar dados do próprio gabinete é administrativo — só ADMIN.
_exigir_admin = exigir_perfil("ADMIN")


def _url_absoluta(request: Request, caminho: str) -> str:
    return str(request.base_url).rstrip("/") + caminho


_CAMINHO_CALLBACK_GOOGLE = "/configuracoes/gabinete/google-agenda/callback"


def flash_message(
    message: str | None = None, category: str = "warning", destino: str = "/configuracoes/gabinete"
) -> RedirectResponse:
    redirect = RedirectResponse(destino, status_code=303)
    if message is not None:
        redirect.set_cookie(
            "flash_message", codificar_flash(message), max_age=10, httponly=True,
            path="/configuracoes", samesite="lax",
        )
        redirect.set_cookie(
            "flash_category", category, max_age=10, httponly=True, path="/configuracoes", samesite="lax"
        )
    return redirect


@router.get("", response_class=HTMLResponse)
def visualizar(request: Request, contexto: ContextoSessao = Depends(_exigir_admin)):
    resposta = templates.TemplateResponse(
        request=request,
        name="configuracoes/gabinete_formulario.html",
        context={
            "titulo": "Gabinete",
            "gabinete": contexto.gabinete,
            "flash_message": decodificar_flash(request.cookies.get("flash_message")),
            "flash_category": request.cookies.get("flash_category", "warning"),
        },
    )
    resposta.delete_cookie("flash_message", path="/configuracoes")
    resposta.delete_cookie("flash_category", path="/configuracoes")
    return resposta


@router.post("")
def atualizar(
    request: Request,
    nome: str = Form(...),
    ativo: bool = Form(False),
    email_institucional: str = Form(""),
    db: Session = Depends(get_db),
    contexto: ContextoSessao = Depends(_exigir_admin),
):
    try:
        GabineteService.atualizar(db, contexto.gabinete, nome, ativo, email_institucional)
    except ValueError as error:
        gabinete_preenchido = SimpleNamespace(
            id=contexto.gabinete.id, nome=nome, ativo=ativo, email_institucional=email_institucional
        )
        return templates.TemplateResponse(
            request=request,
            name="configuracoes/gabinete_formulario.html",
            context={
                "titulo": "Gabinete",
                "gabinete": gabinete_preenchido,
                "erro": str(error),
            },
            status_code=400,
        )
    return flash_message("Gabinete atualizado.", "success")


@router.get("/dashboard", response_class=HTMLResponse)
def personalizar_dashboard(request: Request, contexto: ContextoSessao = Depends(_exigir_admin)):
    resposta = templates.TemplateResponse(
        request=request,
        name="configuracoes/gabinete_dashboard.html",
        context={
            "titulo": "Personalização do Dashboard",
            "cards": CARDS_DASHBOARD,
            "cards_ativos": GabineteService.obter_cards_dashboard(contexto.gabinete),
            "cards_com_tamanho": CARDS_COM_TAMANHO_AJUSTAVEL,
            "tamanho_opcoes": TAMANHOS_CARDS_OPCOES,
            "tamanhos": GabineteService.obter_tamanhos_cards_dashboard(contexto.gabinete),
            "flash_message": decodificar_flash(request.cookies.get("flash_message")),
            "flash_category": request.cookies.get("flash_category", "warning"),
        },
    )
    resposta.delete_cookie("flash_message", path="/configuracoes")
    resposta.delete_cookie("flash_category", path="/configuracoes")
    return resposta


@router.post("/dashboard")
def atualizar_dashboard(
    urgentes: bool = Form(False),
    demandas_hoje: bool = Form(False),
    cadastradas_hoje: bool = Form(False),
    atencao_gabinete: bool = Form(False),
    demandas_por_status: bool = Form(False),
    aniversariantes: bool = Form(False),
    proximos_compromissos: bool = Form(False),
    atalho_relatorios: bool = Form(False),
    bloco_notas: bool = Form(False),
    tamanho_urgentes: str = Form(TAMANHO_CARDS_PADRAO),
    tamanho_demandas_hoje: str = Form(TAMANHO_CARDS_PADRAO),
    tamanho_cadastradas_hoje: str = Form(TAMANHO_CARDS_PADRAO),
    tamanho_atencao_gabinete: str = Form(TAMANHO_CARDS_PADRAO),
    tamanho_demandas_por_status: str = Form(TAMANHO_CARDS_PADRAO),
    tamanho_aniversariantes: str = Form(TAMANHO_CARDS_PADRAO),
    tamanho_proximos_compromissos: str = Form(TAMANHO_CARDS_PADRAO),
    tamanho_atalho_relatorios: str = Form(TAMANHO_CARDS_PADRAO),
    tamanho_bloco_notas: str = Form(TAMANHO_CARDS_PADRAO),
    db: Session = Depends(get_db),
    contexto: ContextoSessao = Depends(_exigir_admin),
):
    # Checkbox desmarcado simplesmente não vem no corpo do POST (padrão
    # HTML) — por isso cada card é seu próprio Form(False) (mesmo padrão
    # já usado em "ativo" no formulário do gabinete acima), nunca lido
    # genericamente: um nome de campo que não existisse aqui seria
    # ignorado de qualquer forma por GabineteService.
    # atualizar_cards_dashboard, que só aceita as chaves de
    # CARDS_DASHBOARD — mas declarar cada um explicitamente também serve
    # de documentação viva de quais cards existem hoje.
    cards_ativos = {
        "urgentes": urgentes,
        "demandas_hoje": demandas_hoje,
        "cadastradas_hoje": cadastradas_hoje,
        "atencao_gabinete": atencao_gabinete,
        "demandas_por_status": demandas_por_status,
        "aniversariantes": aniversariantes,
        "proximos_compromissos": proximos_compromissos,
        "atalho_relatorios": atalho_relatorios,
        "bloco_notas": bloco_notas,
    }
    GabineteService.atualizar_cards_dashboard(db, contexto.gabinete, cards_ativos)
    GabineteService.atualizar_tamanhos_cards_dashboard(
        db,
        contexto.gabinete,
        {
            "urgentes": tamanho_urgentes,
            "demandas_hoje": tamanho_demandas_hoje,
            "cadastradas_hoje": tamanho_cadastradas_hoje,
            "atencao_gabinete": tamanho_atencao_gabinete,
            "demandas_por_status": tamanho_demandas_por_status,
            "aniversariantes": tamanho_aniversariantes,
            "proximos_compromissos": tamanho_proximos_compromissos,
            "atalho_relatorios": tamanho_atalho_relatorios,
            "bloco_notas": tamanho_bloco_notas,
        },
    )
    return flash_message(
        "Personalização do dashboard salva.", "success", destino="/configuracoes/gabinete/dashboard"
    )


@router.get("/link-publico", response_class=HTMLResponse)
def link_publico(request: Request, contexto: ContextoSessao = Depends(obter_contexto_atual)):
    # Deliberadamente obter_contexto_atual (qualquer perfil autenticado do
    # gabinete: ADMIN, VEREADOR ou ASSESSOR), não _exigir_admin — o link
    # público é para uso/divulgação por toda a equipe, não uma
    # configuração administrativa. contexto.gabinete já vem escopado ao
    # gabinete do usuário autenticado (mesma revalidação de sempre em
    # obter_contexto_atual), então isolamento multi-tenant é preservado:
    # ninguém enxerga o link de um gabinete ao qual não pertence. Alterar
    # o gabinete em si (inclusive o public_token) continua exclusivo do
    # ADMIN via as rotas acima (visualizar/atualizar).
    url_publica = GabineteService.montar_url_publica(contexto.gabinete, str(request.base_url))
    return templates.TemplateResponse(
        request=request,
        name="configuracoes/gabinete_link_publico.html",
        context={"titulo": "Link público", "url_publica": url_publica},
    )


@router.get("/link-publico/qrcode.png")
def link_publico_qrcode(
    request: Request, baixar: bool = False, contexto: ContextoSessao = Depends(obter_contexto_atual)
):
    # Mesma autorização da tela acima (qualquer perfil autenticado do
    # gabinete) — o QR Code não é secreto (o link já é público por
    # definição), só precisa de sessão válida com gabinete selecionado,
    # nunca uma rota aberta. `baixar` só troca o Content-Disposition
    # (inline para exibir na própria tela, attachment para o botão
    # "Baixar PNG") — a imagem gerada é sempre a mesma.
    url_publica = GabineteService.montar_url_publica(contexto.gabinete, str(request.base_url))
    png = QrCodeService.gerar_png(url_publica)
    disposicao = "attachment" if baixar else "inline"
    return Response(
        content=png,
        media_type="image/png",
        headers={"Content-Disposition": f'{disposicao}; filename="qrcode-atendimento-cidadao.png"'},
    )


@router.get("/google-agenda", response_class=HTMLResponse)
def google_agenda(request: Request, contexto: ContextoSessao = Depends(_exigir_admin)):
    resposta = templates.TemplateResponse(
        request=request,
        name="configuracoes/gabinete_google_agenda.html",
        context={
            "titulo": "Google Agenda",
            "gabinete": contexto.gabinete,
            "google_calendar_configurado": settings.google_calendar_configurado,
            "flash_message": decodificar_flash(request.cookies.get("flash_message")),
            "flash_category": request.cookies.get("flash_category", "warning"),
        },
    )
    resposta.delete_cookie("flash_message", path="/configuracoes")
    resposta.delete_cookie("flash_category", path="/configuracoes")
    return resposta


@router.get("/google-agenda/conectar")
def google_agenda_conectar(request: Request, contexto: ContextoSessao = Depends(_exigir_admin)):
    destino = "/configuracoes/gabinete/google-agenda"
    if not settings.google_calendar_configurado:
        return flash_message(
            "Integração com o Google Agenda não está configurada neste servidor.", destino=destino
        )
    # state: token aleatório guardado na sessão, devolvido pelo Google no
    # callback — nunca aceitamos um callback cujo state não bata com o que
    # foi gerado aqui (proteção contra CSRF no fluxo OAuth, igual ao fluxo
    # padrão recomendado pelo próprio Google).
    state = secrets.token_urlsafe(32)
    request.session["google_oauth_state"] = state
    url = GoogleCalendarService.montar_url_autorizacao(
        _url_absoluta(request, _CAMINHO_CALLBACK_GOOGLE), state
    )
    return RedirectResponse(url, status_code=302)


@router.get("/google-agenda/callback")
def google_agenda_callback(
    request: Request,
    code: str = "",
    state: str = "",
    error: str = "",
    db: Session = Depends(get_db),
    contexto: ContextoSessao = Depends(_exigir_admin),
):
    destino = "/configuracoes/gabinete/google-agenda"
    state_esperado = request.session.pop("google_oauth_state", None)
    if error:
        return flash_message("Conexão com o Google cancelada.", destino=destino)
    if not state or not state_esperado or not secrets.compare_digest(state, state_esperado):
        return flash_message(
            "Não foi possível validar a autorização do Google. Tente conectar novamente.",
            destino=destino,
        )
    if not code:
        return flash_message("O Google não retornou um código de autorização.", destino=destino)
    try:
        resultado = GoogleCalendarService.trocar_codigo_por_token(
            code, _url_absoluta(request, _CAMINHO_CALLBACK_GOOGLE)
        )
    except (GoogleCalendarNaoConfiguradoError, GoogleCalendarError) as erro:
        return flash_message(str(erro), destino=destino)
    GabineteService.conectar_google_calendar(
        db, contexto.gabinete, resultado["refresh_token"], resultado["email"], contexto.usuario.id
    )
    return flash_message("Google Agenda conectado com sucesso.", "success", destino=destino)


@router.post("/google-agenda/desconectar")
def google_agenda_desconectar(
    db: Session = Depends(get_db), contexto: ContextoSessao = Depends(_exigir_admin)
):
    # Revogação é best-effort (ver GoogleCalendarService.revogar) — mesmo
    # que o Google não confirme, o gabinete é desconectado localmente de
    # qualquer forma, para nunca deixar o ADMIN preso sem conseguir trocar
    # de conta.
    if contexto.gabinete.google_calendar_refresh_token:
        GoogleCalendarService.revogar(contexto.gabinete.google_calendar_refresh_token)
    GabineteService.desconectar_google_calendar(db, contexto.gabinete)
    return flash_message(
        "Google Agenda desconectado.", "success", destino="/configuracoes/gabinete/google-agenda"
    )


@router.get("/mensagens-whatsapp", response_class=HTMLResponse)
def mensagens_whatsapp(request: Request, contexto: ContextoSessao = Depends(_exigir_admin)):
    resposta = templates.TemplateResponse(
        request=request,
        name="configuracoes/gabinete_mensagens_whatsapp.html",
        context={
            "titulo": "Mensagens do WhatsApp",
            "mensagem_aniversario": contexto.gabinete.mensagem_whatsapp_aniversario
            or WhatsappLinkService.MENSAGEM_ANIVERSARIO_PADRAO,
            "mensagem_demanda": contexto.gabinete.mensagem_whatsapp_demanda
            or WhatsappLinkService.MENSAGEM_DEMANDA_PADRAO,
            "mensagem_aniversario_padrao_json": json.dumps(WhatsappLinkService.MENSAGEM_ANIVERSARIO_PADRAO),
            "mensagem_demanda_padrao_json": json.dumps(WhatsappLinkService.MENSAGEM_DEMANDA_PADRAO),
            "flash_message": decodificar_flash(request.cookies.get("flash_message")),
            "flash_category": request.cookies.get("flash_category", "warning"),
        },
    )
    resposta.delete_cookie("flash_message", path="/configuracoes")
    resposta.delete_cookie("flash_category", path="/configuracoes")
    return resposta


@router.post("/mensagens-whatsapp")
def atualizar_mensagens_whatsapp(
    request: Request,
    mensagem_aniversario: str = Form(""),
    mensagem_demanda: str = Form(""),
    db: Session = Depends(get_db),
    contexto: ContextoSessao = Depends(_exigir_admin),
):
    try:
        GabineteService.atualizar_mensagens_whatsapp(
            db, contexto.gabinete, mensagem_aniversario, mensagem_demanda
        )
    except ValueError as error:
        return templates.TemplateResponse(
            request=request,
            name="configuracoes/gabinete_mensagens_whatsapp.html",
            context={
                "titulo": "Mensagens do WhatsApp",
                "mensagem_aniversario": mensagem_aniversario,
                "mensagem_demanda": mensagem_demanda,
                "mensagem_aniversario_padrao_json": json.dumps(WhatsappLinkService.MENSAGEM_ANIVERSARIO_PADRAO),
                "mensagem_demanda_padrao_json": json.dumps(WhatsappLinkService.MENSAGEM_DEMANDA_PADRAO),
                "erro": str(error),
            },
            status_code=400,
        )
    return flash_message(
        "Mensagens do WhatsApp salvas.", "success", destino="/configuracoes/gabinete/mensagens-whatsapp"
    )
