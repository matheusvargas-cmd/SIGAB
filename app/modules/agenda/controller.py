from datetime import date, datetime, time, timedelta
from types import SimpleNamespace

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.core.config import TEMPLATES_DIR
from app.core.contexto import ContextoSessao, obter_contexto_atual
from app.core.database import get_db
from app.core.flash import codificar_flash, decodificar_flash
from app.models.agenda import Agenda
from app.services.agenda_csv_service import AgendaCsvService
from app.services.agenda_service import STATUS_OPCOES, AgendaService
from app.services.eleitor_service import EleitorService
from app.services.google_calendar_service import (
    GoogleCalendarError,
    GoogleCalendarNaoConfiguradoError,
    GoogleCalendarService,
)

router = APIRouter(prefix="/agenda", tags=["Agenda"])
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


def flash_message(
    message: str | None = None, category: str = "warning"
) -> RedirectResponse:
    redirect = RedirectResponse("/agenda", status_code=303)
    if message is not None:
        redirect.set_cookie(
            "flash_message", codificar_flash(message), max_age=10, httponly=True,
            path="/agenda", samesite="lax",
        )
        redirect.set_cookie(
            "flash_category", category, max_age=10, httponly=True, path="/agenda", samesite="lax"
        )
    return redirect


def _opcoes_formulario(db: Session) -> dict:
    return {
        "status_opcoes": STATUS_OPCOES,
    }


def _para_formulario(compromisso: Agenda) -> SimpleNamespace:
    return SimpleNamespace(
        id=compromisso.id,
        eleitor_id=compromisso.eleitor_id,
        titulo=compromisso.titulo,
        descricao=compromisso.descricao,
        data=compromisso.inicio.date() if compromisso.inicio else None,
        hora_inicio=compromisso.inicio.time() if compromisso.inicio else None,
        hora_fim=compromisso.fim.time() if compromisso.fim else None,
        local=compromisso.local,
        responsavel=compromisso.responsavel,
        telefone_contato=compromisso.telefone_contato,
        status=compromisso.status,
    )


def _data_segura(valor: str) -> date | None:
    """Converte a string de uma data vinda de querystring (campo
    rascunho=1 de novo()/editar() abaixo) com segurança. Nunca declarado
    como `date | None` direto no parâmetro da rota: ao contrário de um
    campo de formulário (POST, Form(None)), o FastAPI NÃO trata string
    vazia como None para um parâmetro de query — tenta converter "" para
    date e devolve 422. Como o campo de data do formulário, quando ainda
    não preenchido, sempre chega vazio nessas idas e vindas de busca de
    eleitor, precisa ser sempre string aqui, convertida à mão."""
    if not valor or not valor.strip():
        return None
    try:
        return date.fromisoformat(valor.strip())
    except ValueError:
        return None


def _hora_segura(valor: str) -> time | None:
    """Mesmo motivo de _data_segura() acima, para os campos de horário
    (hora_inicio/hora_fim)."""
    if not valor or not valor.strip():
        return None
    try:
        return time.fromisoformat(valor.strip())
    except ValueError:
        return None


def _montar_compromisso_preenchido(
    id: int | None,
    eleitor_id: str,
    titulo: str,
    descricao: str | None,
    data: date | None,
    hora_inicio: time | None,
    hora_fim: time | None,
    local: str | None,
    responsavel: str | None,
    telefone_contato: str | None,
    status: str | None,
) -> SimpleNamespace:
    """Monta o rascunho (SimpleNamespace, nunca persistido) que o
    formulário volta a exibir: tanto quando a criação/edição falha
    (ValueError, ver criar()/atualizar()) quanto quando a pessoa clica em
    Buscar/Selecionar/Trocar eleitor sem ainda ter salvado nada (ver
    novo()/editar(), parâmetro `rascunho`) — um único lugar que monta esse
    objeto, nunca duas versões que podem divergir."""
    return SimpleNamespace(
        id=id,
        eleitor_id=int(eleitor_id) if eleitor_id.isdigit() else None,
        titulo=titulo,
        descricao=descricao,
        data=data,
        hora_inicio=hora_inicio,
        hora_fim=hora_fim,
        local=local,
        responsavel=responsavel,
        telefone_contato=telefone_contato,
        status=status,
    )


@router.get("", response_class=HTMLResponse)
def listar(
    request: Request,
    pesquisa: str = "",
    pagina: int = 1,
    db: Session = Depends(get_db),
    contexto: ContextoSessao = Depends(obter_contexto_atual),
):
    compromissos, pagina_atual, total_paginas = AgendaService.listar(
        db, contexto.gabinete_id, pesquisa, pagina
    )
    resposta = templates.TemplateResponse(
        request=request,
        name="agenda/lista.html",
        context={
            "titulo": "Agenda",
            "compromissos": compromissos,
            "agora": datetime.now(),
            "pesquisa": pesquisa,
            "pagina_atual": pagina_atual,
            "total_paginas": total_paginas,
            "flash_message": decodificar_flash(request.cookies.get("flash_message")),
            "flash_category": request.cookies.get("flash_category", "warning"),
        },
    )
    resposta.delete_cookie("flash_message", path="/agenda")
    resposta.delete_cookie("flash_category", path="/agenda")
    return resposta


@router.get("/importar", response_class=HTMLResponse)
def importar_pagina(request: Request, contexto: ContextoSessao = Depends(obter_contexto_atual)):
    return templates.TemplateResponse(
        request=request,
        name="agenda/importar.html",
        context={"titulo": "Importar agenda", "resultado": None},
    )


@router.post("/importar", response_class=HTMLResponse)
def importar_csv(
    request: Request,
    arquivo: UploadFile = File(...),
    db: Session = Depends(get_db),
    contexto: ContextoSessao = Depends(obter_contexto_atual),
):
    # Rota síncrona de propósito — ver comentário equivalente em
    # app/modules/eleitores/controller.py:importar_csv().
    conteudo = arquivo.file.read()
    resultado = AgendaCsvService.importar_compromisso_historico(db, contexto.gabinete_id, conteudo)
    return templates.TemplateResponse(
        request=request,
        name="agenda/importar.html",
        context={"titulo": "Importar agenda", "resultado": resultado},
    )


@router.get("/novo", response_class=HTMLResponse)
def novo(
    request: Request,
    pesquisa_eleitor: str = "",
    selecionar_eleitor_id: int | None = None,
    sem_eleitor: bool = False,
    rascunho: bool = False,
    titulo: str = "",
    descricao: str = "",
    data: str = "",
    hora_inicio: str = "",
    hora_fim: str = "",
    local: str = "",
    responsavel: str = "",
    telefone_contato: str = "",
    status: str = "",
    db: Session = Depends(get_db),
    contexto: ContextoSessao = Depends(obter_contexto_atual),
):
    eleitor_atual, eleitor_resolvido = EleitorService.resolver_selecao(
        db, contexto.gabinete_id, selecionar_eleitor_id, sem_eleitor=sem_eleitor
    )
    resultados_busca_eleitor = []
    # rascunho=1 (não pesquisa_eleitor.strip()) é o que decide se já
    # busca: clicar em "Buscar" com o campo vazio deve listar todos os
    # eleitores do gabinete (EleitorService.listar sem termo não filtra
    # nada), não ficar sem mostrar nada só porque o texto está em branco.
    # Continua sem listar nada na primeira visita à tela (sem rascunho).
    if not eleitor_resolvido and rascunho:
        resultados_busca_eleitor, _, _ = EleitorService.listar(
            db, contexto.gabinete_id, pesquisa_eleitor, 1
        )

    # rascunho=1 é o marcador (sempre presente como campo oculto no
    # próprio formulário — ver agenda/formulario.html) de que esta
    # requisição GET veio de um clique em Buscar/Selecionar/Trocar/
    # Continuar sem eleitor/Cadastrar novo eleitor DENTRO do formulário
    # (nunca de uma navegação nova para /agenda/novo) — só então os
    # campos abaixo (já digitados antes de buscar o eleitor) substituem
    # o formulário em branco de sempre.
    compromisso = None
    if rascunho:
        compromisso = _montar_compromisso_preenchido(
            None, "", titulo, descricao, _data_segura(data), _hora_segura(hora_inicio),
            _hora_segura(hora_fim), local, responsavel, telefone_contato, status,
        )

    return templates.TemplateResponse(
        request=request,
        name="agenda/formulario.html",
        context={
            "titulo": "Novo compromisso",
            "compromisso": compromisso,
            "eleitor_atual": eleitor_atual,
            "eleitor_resolvido": eleitor_resolvido,
            "obrigatorio": False,
            # Só em Agenda (eleitor opcional): o campo Título começa com o
            # foco, não a busca de eleitor — ela só assume o foco depois de
            # uma busca de verdade (ver _busca_eleitor_inline.html e o
            # próprio campo Título abaixo). Demandas nunca declara isso, e
            # mantém o comportamento de sempre (eleitor obrigatório sempre
            # focado primeiro).
            "rascunho": rascunho,
            "acao_busca": "/agenda/novo",
            "pesquisa_eleitor": pesquisa_eleitor,
            "resultados_busca_eleitor": resultados_busca_eleitor,
            **_opcoes_formulario(db),
        },
    )


@router.post("/novo")
def criar(
    request: Request,
    eleitor_id: str = Form(""),
    titulo: str = Form(...),
    descricao: str | None = Form(None),
    data: date | None = Form(None),
    hora_inicio: time | None = Form(None),
    hora_fim: time | None = Form(None),
    local: str | None = Form(None),
    responsavel: str | None = Form(None),
    telefone_contato: str | None = Form(None),
    status: str | None = Form(None),
    db: Session = Depends(get_db),
    contexto: ContextoSessao = Depends(obter_contexto_atual),
):
    try:
        compromisso_criado = AgendaService.criar(
            db,
            contexto.gabinete_id,
            titulo,
            descricao,
            data,
            hora_inicio,
            hora_fim,
            local,
            responsavel,
            telefone_contato,
            status,
            eleitor_id,
        )
    except ValueError as error:
        compromisso_preenchido = _montar_compromisso_preenchido(
            None, eleitor_id, titulo, descricao, data, hora_inicio, hora_fim, local, responsavel,
            telefone_contato, status,
        )
        eleitor_atual = (
            EleitorService.obter_por_id(db, contexto.gabinete_id, compromisso_preenchido.eleitor_id)
            if compromisso_preenchido.eleitor_id
            else None
        )
        return templates.TemplateResponse(
            request=request,
            name="agenda/formulario.html",
            context={
                "titulo": "Novo compromisso",
                "compromisso": compromisso_preenchido,
                "eleitor_atual": eleitor_atual,
                "eleitor_resolvido": True,
                "obrigatorio": False,
                "acao_busca": "/agenda/novo",
                "pesquisa_eleitor": "",
                "resultados_busca_eleitor": [],
                "erro": str(error),
                **_opcoes_formulario(db),
            },
            status_code=400,
        )
    # Gabinete com Google Agenda conectado: em vez de já voltar pra lista,
    # pergunta na hora se quer mandar esse compromisso pro Google Agenda —
    # evita o usuário ter que ir até a listagem e abrir o compromisso de
    # novo só pra clicar em "Enviar pro Google Agenda". Sem conexão, não
    # há nada pra oferecer: mantém o fluxo de sempre.
    if contexto.gabinete.google_calendar_conectado:
        return templates.TemplateResponse(
            request=request,
            name="agenda/confirmar_google.html",
            context={"titulo": "Compromisso cadastrado", "compromisso": compromisso_criado},
        )
    return flash_message("Compromisso cadastrado.", "success")


@router.get("/{agenda_id}", response_class=HTMLResponse)
def visualizar(
    request: Request,
    agenda_id: int,
    db: Session = Depends(get_db),
    contexto: ContextoSessao = Depends(obter_contexto_atual),
):
    compromisso = AgendaService.obter_por_id(db, contexto.gabinete_id, agenda_id)
    if compromisso is None:
        return flash_message("Compromisso não encontrado.")
    return templates.TemplateResponse(
        request=request,
        name="agenda/visualizar.html",
        context={
            "titulo": compromisso.titulo,
            "compromisso": compromisso,
            "google_calendar_conectado": contexto.gabinete.google_calendar_conectado,
        },
    )


@router.post("/{agenda_id}/google-agenda")
def enviar_google_agenda(
    agenda_id: int,
    db: Session = Depends(get_db),
    contexto: ContextoSessao = Depends(obter_contexto_atual),
):
    # Qualquer perfil autenticado do gabinete pode enviar (mesma agenda
    # compartilhada por toda a equipe, ver Gabinete.
    # google_calendar_refresh_token) — nunca _exigir_admin aqui, isso é
    # ação do dia a dia, não configuração administrativa.
    compromisso = AgendaService.obter_por_id(db, contexto.gabinete_id, agenda_id)
    if compromisso is None:
        return flash_message("Compromisso não encontrado.")
    refresh_token = contexto.gabinete.google_calendar_refresh_token
    if not refresh_token:
        return flash_message(
            "Conecte o Google Agenda em Configurações > Gabinete antes de enviar."
        )
    # Google Agenda exige um horário de término — um compromisso sem "fim"
    # preenchido (campo opcional no formulário) ganha 1h de duração só
    # para o envio, sem alterar o compromisso salvo no SIGAB.
    fim = compromisso.fim or (compromisso.inicio + timedelta(hours=1))
    try:
        resultado = GoogleCalendarService.criar_ou_atualizar_evento(
            refresh_token,
            compromisso.google_calendar_event_id,
            compromisso.titulo,
            compromisso.descricao,
            compromisso.local,
            compromisso.inicio,
            fim,
        )
    except (GoogleCalendarNaoConfiguradoError, GoogleCalendarError) as erro:
        return flash_message(str(erro))
    compromisso.google_calendar_event_id = resultado["id"]
    compromisso.google_calendar_link = resultado.get("htmlLink")
    db.commit()
    return flash_message("Compromisso enviado para o Google Agenda.", "success")


@router.get("/{agenda_id}/editar", response_class=HTMLResponse)
def editar(
    request: Request,
    agenda_id: int,
    pesquisa_eleitor: str = "",
    selecionar_eleitor_id: int | None = None,
    trocar_eleitor: bool = False,
    sem_eleitor: bool = False,
    rascunho: bool = False,
    titulo: str = "",
    descricao: str = "",
    data: str = "",
    hora_inicio: str = "",
    hora_fim: str = "",
    local: str = "",
    responsavel: str = "",
    telefone_contato: str = "",
    status: str = "",
    db: Session = Depends(get_db),
    contexto: ContextoSessao = Depends(obter_contexto_atual),
):
    compromisso = AgendaService.obter_por_id(db, contexto.gabinete_id, agenda_id)
    if compromisso is None:
        return flash_message("Compromisso não encontrado.")

    eleitor_atual, eleitor_resolvido = EleitorService.resolver_selecao(
        db,
        contexto.gabinete_id,
        selecionar_eleitor_id,
        compromisso.eleitor_id,
        trocar_eleitor,
        sem_eleitor,
        ja_existe=True,
    )
    resultados_busca_eleitor = []
    # rascunho=1 (não pesquisa_eleitor.strip()) é o que decide se já
    # busca: clicar em "Buscar" com o campo vazio deve listar todos os
    # eleitores do gabinete (EleitorService.listar sem termo não filtra
    # nada), não ficar sem mostrar nada só porque o texto está em branco.
    # Continua sem listar nada na primeira visita à tela (sem rascunho).
    if not eleitor_resolvido and rascunho:
        resultados_busca_eleitor, _, _ = EleitorService.listar(
            db, contexto.gabinete_id, pesquisa_eleitor, 1
        )

    # Mesmo marcador rascunho=1 de novo() acima: só substitui os campos
    # já carregados do banco pelo que a pessoa já tinha digitado quando
    # clicou em Buscar/Selecionar/Trocar eleitor no meio da edição — uma
    # navegação comum para /agenda/{id}/editar (sem rascunho) continua
    # mostrando exatamente o que está salvo, como sempre.
    compromisso_formulario = (
        _montar_compromisso_preenchido(
            agenda_id, "", titulo, descricao, _data_segura(data), _hora_segura(hora_inicio),
            _hora_segura(hora_fim), local, responsavel, telefone_contato, status,
        )
        if rascunho
        else _para_formulario(compromisso)
    )

    return templates.TemplateResponse(
        request=request,
        name="agenda/formulario.html",
        context={
            "titulo": "Editar compromisso",
            "compromisso": compromisso_formulario,
            "eleitor_atual": eleitor_atual,
            "eleitor_resolvido": eleitor_resolvido,
            "rascunho": rascunho,
            "obrigatorio": False,
            "acao_busca": f"/agenda/{agenda_id}/editar",
            "pesquisa_eleitor": pesquisa_eleitor,
            "resultados_busca_eleitor": resultados_busca_eleitor,
            **_opcoes_formulario(db),
        },
    )


@router.post("/{agenda_id}/editar")
def atualizar(
    request: Request,
    agenda_id: int,
    eleitor_id: str = Form(""),
    titulo: str = Form(...),
    descricao: str | None = Form(None),
    data: date | None = Form(None),
    hora_inicio: time | None = Form(None),
    hora_fim: time | None = Form(None),
    local: str | None = Form(None),
    responsavel: str | None = Form(None),
    telefone_contato: str | None = Form(None),
    status: str | None = Form(None),
    db: Session = Depends(get_db),
    contexto: ContextoSessao = Depends(obter_contexto_atual),
):
    compromisso = AgendaService.obter_por_id(db, contexto.gabinete_id, agenda_id)
    if compromisso is None:
        return flash_message("Compromisso não encontrado.")
    try:
        AgendaService.atualizar(
            db,
            compromisso,
            titulo,
            descricao,
            data,
            hora_inicio,
            hora_fim,
            local,
            responsavel,
            telefone_contato,
            status,
            eleitor_id,
        )
    except ValueError as error:
        compromisso_preenchido = _montar_compromisso_preenchido(
            agenda_id, eleitor_id, titulo, descricao, data, hora_inicio, hora_fim, local,
            responsavel, telefone_contato, status,
        )
        eleitor_atual = (
            EleitorService.obter_por_id(db, contexto.gabinete_id, compromisso_preenchido.eleitor_id)
            if compromisso_preenchido.eleitor_id
            else None
        )
        return templates.TemplateResponse(
            request=request,
            name="agenda/formulario.html",
            context={
                "titulo": "Editar compromisso",
                "compromisso": compromisso_preenchido,
                "eleitor_atual": eleitor_atual,
                "eleitor_resolvido": True,
                "obrigatorio": False,
                "acao_busca": f"/agenda/{agenda_id}/editar",
                "pesquisa_eleitor": "",
                "resultados_busca_eleitor": [],
                "erro": str(error),
                **_opcoes_formulario(db),
            },
            status_code=400,
        )
    return flash_message("Compromisso atualizado.", "success")


@router.post("/{agenda_id}/excluir")
def excluir(
    agenda_id: int,
    db: Session = Depends(get_db),
    contexto: ContextoSessao = Depends(obter_contexto_atual),
):
    compromisso = AgendaService.obter_por_id(db, contexto.gabinete_id, agenda_id)
    if compromisso is None:
        return flash_message("Compromisso não encontrado.")
    # Best-effort (ver GoogleCalendarService.excluir_evento): nunca
    # bloqueia a exclusão local por uma falha de comunicação com o
    # Google, só evita deixar um evento órfão na agenda do gabinete
    # quando a chamada funciona.
    if compromisso.google_calendar_event_id and contexto.gabinete.google_calendar_refresh_token:
        GoogleCalendarService.excluir_evento(
            contexto.gabinete.google_calendar_refresh_token, compromisso.google_calendar_event_id
        )
    AgendaService.excluir(db, compromisso)
    return flash_message("Compromisso excluído.", "success")
