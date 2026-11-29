"""Central de Ajuda — manual de dúvidas do sistema, disponível para
qualquer perfil autenticado (não é configuração administrativa, é
material de consulta para toda a equipe). Conteúdo inteiramente
estático (renderizado direto do template, sem consulta ao banco) —
atualizar o manual é editar app/templates/ajuda/index.html."""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from app.core.config import TEMPLATES_DIR
from app.core.contexto import ContextoSessao, obter_contexto_atual

router = APIRouter(prefix="/ajuda", tags=["Ajuda"])
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


@router.get("", response_class=HTMLResponse)
def index(request: Request, contexto: ContextoSessao = Depends(obter_contexto_atual)):
    return templates.TemplateResponse(
        request=request, name="ajuda/index.html", context={"titulo": "Ajuda"}
    )
