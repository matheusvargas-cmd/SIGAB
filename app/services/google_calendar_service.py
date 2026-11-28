"""Client HTTP isolado para a integração com o Google Agenda (Google
Calendar API v3 + OAuth 2.0) — mão única (SIGAB -> Google, por clique
explícito do usuário em "Enviar pro Google Agenda"), conexão por gabinete
(não por usuário individual — ver Gabinete.google_calendar_refresh_token).

Responsabilidade única: conversar com o Google (autenticação OAuth,
montar a requisição, interpretar resposta/erro). Nenhuma regra de negócio
de gabinete/compromisso mora aqui — quem decide o que fazer com o
resultado é app/modules/gabinete/controller.py (conectar/desconectar) e
app/modules/agenda/controller.py (enviar/atualizar evento).

Usa urllib (biblioteca padrão), mesmo espírito de app/services/
asaas_service.py: não adicionar uma dependência HTTP nova (requests/
httpx) nem o SDK oficial do Google (google-api-python-client), que traz
dezenas de dependências transitivas só para um punhado de chamadas REST
simples.

Endpoints conferidos na documentação oficial do Google (novembro de 2026):
  - Autorização (tela de consentimento): GET
    https://accounts.google.com/o/oauth2/v2/auth
  - Troca de código/refresh por token: POST
    https://oauth2.googleapis.com/token (corpo form-urlencoded, não JSON)
  - Revogação: POST https://oauth2.googleapis.com/revoke (idem,
    form-urlencoded)
  - Quem é o usuário conectado: GET
    https://www.googleapis.com/oauth2/v2/userinfo (Bearer access_token)
  - Eventos: POST/PATCH/DELETE
    https://www.googleapis.com/calendar/v3/calendars/{calendarId}/events
    (corpo JSON, Bearer access_token) — usamos sempre calendarId="primary"
    (a agenda principal da conta conectada), não uma agenda secundária.

Escopo pedido é sempre o mínimo necessário: calendar.events (criar/
atualizar/excluir eventos, sem listar/gerenciar as agendas em si) +
userinfo.email (só para exibir "conectado como fulano@gmail.com" na
tela de configuração).
"""

import json
import logging
import urllib.error
import urllib.request
from datetime import datetime
from urllib.parse import urlencode

from app.core.config import settings
from app.core.tempo import FUSO_OPERACIONAL

logger = logging.getLogger(__name__)

URL_AUTORIZACAO = "https://accounts.google.com/o/oauth2/v2/auth"
URL_TOKEN = "https://oauth2.googleapis.com/token"
URL_REVOGACAO = "https://oauth2.googleapis.com/revoke"
URL_USERINFO = "https://www.googleapis.com/oauth2/v2/userinfo"
URL_CALENDAR_API = "https://www.googleapis.com/calendar/v3"

ESCOPOS = "https://www.googleapis.com/auth/calendar.events https://www.googleapis.com/auth/userinfo.email"

TIMEOUT_SEGUNDOS = 15


class GoogleCalendarNaoConfiguradoError(Exception):
    """GOOGLE_CLIENT_ID/GOOGLE_CLIENT_SECRET ausentes — nenhuma chamada é
    feita sem as credenciais do projeto OAuth configuradas no servidor."""


class GoogleCalendarError(Exception):
    """Erro de comunicação com o Google (HTTP != 2xx, timeout, token
    revogado, resposta em formato inesperado). Nunca inclui o
    client_secret nem o refresh_token na mensagem nem em log."""


class GoogleCalendarService:
    @staticmethod
    def _exigir_configurado() -> None:
        if not settings.google_calendar_configurado:
            raise GoogleCalendarNaoConfiguradoError(
                "GOOGLE_CLIENT_ID/GOOGLE_CLIENT_SECRET não configurados."
            )

    @staticmethod
    def montar_url_autorizacao(redirect_uri: str, state: str) -> str:
        GoogleCalendarService._exigir_configurado()
        parametros = {
            "client_id": settings.google_client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": ESCOPOS,
            # access_type=offline + prompt=consent: garante que o Google
            # devolva um refresh_token mesmo que este gabinete já tenha
            # autorizado antes (sem prompt=consent, uma segunda
            # autorização do mesmo usuário não reemite o refresh_token).
            "access_type": "offline",
            "prompt": "consent",
            "include_granted_scopes": "true",
            "state": state,
        }
        return f"{URL_AUTORIZACAO}?{urlencode(parametros)}"

    @staticmethod
    def _requisitar_token(dados_formulario: dict) -> dict:
        corpo = urlencode(dados_formulario).encode("utf-8")
        requisicao = urllib.request.Request(
            URL_TOKEN,
            data=corpo,
            method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        try:
            with urllib.request.urlopen(requisicao, timeout=TIMEOUT_SEGUNDOS) as resposta:
                return json.loads(resposta.read().decode("utf-8"))
        except urllib.error.HTTPError as erro:
            corpo_erro = erro.read().decode("utf-8", errors="replace")
            logger.error("Google OAuth respondeu %s em /token: %s", erro.code, corpo_erro)
            raise GoogleCalendarError(
                "Não foi possível validar a autorização do Google. Tente conectar novamente."
            ) from erro
        except urllib.error.URLError as erro:
            logger.error("Falha de rede ao chamar o Google OAuth (/token): %s", erro)
            raise GoogleCalendarError("Falha de rede ao conectar com o Google.") from erro

    @staticmethod
    def trocar_codigo_por_token(code: str, redirect_uri: str) -> dict:
        """Troca o `code` do callback OAuth pelos tokens iniciais. Retorna
        {"refresh_token", "email"} — o access_token em si nunca é
        devolvido/persistido (ver docstring da classe), só usado aqui
        dentro para a chamada de userinfo logo em seguida."""
        GoogleCalendarService._exigir_configurado()
        tokens = GoogleCalendarService._requisitar_token(
            {
                "code": code,
                "client_id": settings.google_client_id,
                "client_secret": settings.google_client_secret,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            }
        )
        refresh_token = tokens.get("refresh_token")
        if not refresh_token:
            # Acontece quando o Google autoriza sem emitir um novo
            # refresh_token (ex.: usuário já tinha autorizado antes e o
            # prompt=consent não foi respeitado por algum motivo) — sem
            # ele, não há como renovar o access_token depois, então trata
            # como falha em vez de conectar "pela metade".
            raise GoogleCalendarError(
                "O Google não devolveu autorização permanente. Tente conectar novamente."
            )
        email = GoogleCalendarService._obter_email(tokens["access_token"])
        return {"refresh_token": refresh_token, "email": email}

    @staticmethod
    def _obter_email(access_token: str) -> str | None:
        requisicao = urllib.request.Request(
            URL_USERINFO, headers={"Authorization": f"Bearer {access_token}"}
        )
        try:
            with urllib.request.urlopen(requisicao, timeout=TIMEOUT_SEGUNDOS) as resposta:
                dados = json.loads(resposta.read().decode("utf-8"))
        except (urllib.error.HTTPError, urllib.error.URLError) as erro:
            # Não é crítico o suficiente para falhar a conexão inteira —
            # só exibiríamos "conectado como ..." sem o e-mail. A conexão
            # em si (refresh_token) já está garantida neste ponto.
            logger.warning("Falha ao obter e-mail da conta Google conectada: %s", erro)
            return None
        return dados.get("email")

    @staticmethod
    def _obter_access_token(refresh_token: str) -> str:
        tokens = GoogleCalendarService._requisitar_token(
            {
                "refresh_token": refresh_token,
                "client_id": settings.google_client_id,
                "client_secret": settings.google_client_secret,
                "grant_type": "refresh_token",
            }
        )
        access_token = tokens.get("access_token")
        if not access_token:
            raise GoogleCalendarError("Google não devolveu um access_token válido.")
        return access_token

    @staticmethod
    def revogar(refresh_token: str) -> None:
        """Best-effort: usado ao desconectar — se o Google já tiver
        revogado por fora (ex.: usuário removeu o acesso pela própria
        conta Google), uma falha aqui nunca deve impedir o gabinete de
        desconectar localmente (ver chamador, GabineteService/controller)."""
        corpo = urlencode({"token": refresh_token}).encode("utf-8")
        requisicao = urllib.request.Request(
            URL_REVOGACAO,
            data=corpo,
            method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        try:
            with urllib.request.urlopen(requisicao, timeout=TIMEOUT_SEGUNDOS):
                pass
        except (urllib.error.HTTPError, urllib.error.URLError) as erro:
            logger.warning("Falha ao revogar token do Google Agenda (ignorada): %s", erro)

    @staticmethod
    def _requisitar_calendar(metodo: str, caminho: str, refresh_token: str, corpo: dict | None = None) -> dict:
        access_token = GoogleCalendarService._obter_access_token(refresh_token)
        dados = json.dumps(corpo).encode("utf-8") if corpo is not None else None
        requisicao = urllib.request.Request(
            f"{URL_CALENDAR_API}{caminho}",
            data=dados,
            method=metodo,
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(requisicao, timeout=TIMEOUT_SEGUNDOS) as resposta:
                corpo_resposta = resposta.read().decode("utf-8")
        except urllib.error.HTTPError as erro:
            corpo_erro = erro.read().decode("utf-8", errors="replace")
            logger.error(
                "Google Calendar respondeu %s para %s %s: %s", erro.code, metodo, caminho, corpo_erro
            )
            if erro.code in (401, 403):
                raise GoogleCalendarError(
                    "A conexão com o Google Agenda expirou ou foi revogada. "
                    "Reconecte em Configurações > Gabinete > Google Agenda."
                ) from erro
            raise GoogleCalendarError(
                f"Google Agenda respondeu {erro.code} para {metodo} {caminho}."
            ) from erro
        except urllib.error.URLError as erro:
            logger.error("Falha de rede ao chamar o Google Agenda (%s %s): %s", metodo, caminho, erro)
            raise GoogleCalendarError("Falha de rede ao conectar com o Google Agenda.") from erro

        if not corpo_resposta:
            return {}
        try:
            return json.loads(corpo_resposta)
        except ValueError as erro:
            raise GoogleCalendarError("Resposta do Google Agenda não é JSON válido.") from erro

    @staticmethod
    def _montar_evento(
        titulo: str,
        descricao: str | None,
        local: str | None,
        inicio: datetime,
        fim: datetime,
    ) -> dict:
        # inicio/fim já são o horário de parede do gabinete (mesma
        # convenção naive-mas-local do resto do sistema — ver
        # app/core/tempo.py); enviar timeZone explícito evita qualquer
        # conversão para UTC pelo Google ou por nós.
        fuso = str(FUSO_OPERACIONAL)
        return {
            "summary": titulo,
            "description": descricao or None,
            "location": local or None,
            "start": {"dateTime": inicio.strftime("%Y-%m-%dT%H:%M:%S"), "timeZone": fuso},
            "end": {"dateTime": fim.strftime("%Y-%m-%dT%H:%M:%S"), "timeZone": fuso},
        }

    @staticmethod
    def criar_ou_atualizar_evento(
        refresh_token: str,
        event_id: str | None,
        titulo: str,
        descricao: str | None,
        local: str | None,
        inicio: datetime,
        fim: datetime,
    ) -> dict:
        """Cria o evento (event_id ainda nulo) ou atualiza o já existente
        (PATCH, nunca cria um segundo) — idempotente do lado do SIGAB:
        chamar de novo com o mesmo compromisso sempre reflete o estado
        atual dele no Google Agenda, nunca duplica. Retorna {"id",
        "htmlLink"} para o chamador persistir em Agenda."""
        corpo = GoogleCalendarService._montar_evento(titulo, descricao, local, inicio, fim)
        if event_id:
            resultado = GoogleCalendarService._requisitar_calendar(
                "PATCH", f"/calendars/primary/events/{event_id}", refresh_token, corpo
            )
        else:
            resultado = GoogleCalendarService._requisitar_calendar(
                "POST", "/calendars/primary/events", refresh_token, corpo
            )
        return {"id": resultado["id"], "htmlLink": resultado.get("htmlLink")}

    @staticmethod
    def excluir_evento(refresh_token: str, event_id: str) -> None:
        """Best-effort: usado quando o compromisso correspondente é
        excluído no SIGAB — nunca deve impedir a exclusão local (ver
        chamador). Um evento já removido do lado do Google (404) ou uma
        conexão revogada (401/403) são tratados como "nada a fazer", não
        como erro a propagar."""
        try:
            GoogleCalendarService._requisitar_calendar(
                "DELETE", f"/calendars/primary/events/{event_id}", refresh_token
            )
        except GoogleCalendarError as erro:
            logger.warning("Falha ao excluir evento no Google Agenda (ignorada): %s", erro)
