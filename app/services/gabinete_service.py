import json
import secrets
from datetime import date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import gerar_hash_senha
from app.core.tempo import agora_operacional, hoje_operacional
from app.models.agenda import Agenda
from app.models.categoria import Categoria
from app.models.demanda import Demanda
from app.models.eleitor import Eleitor
from app.models.gabinete import DIAS_TRIAL_PADRAO, PLANO_OPCOES, STATUS_ASSINATURA_OPCOES, Gabinete
from app.models.membro_gabinete import MembroGabinete
from app.models.usuario import Usuario
from app.services.demanda_service import CATEGORIAS
from app.services.whatsapp_link_service import WhatsappLinkService

NOME_MINIMO_CARACTERES = 2
SENHA_MINIMO_CARACTERES = 8

# Catálogo de cards que o dashboard sabe exibir, com rótulo (tela de
# personalização) e se vem ligado por padrão para um gabinete que nunca
# mexeu nisso. Único lugar que define essa lista — tanto a tela de
# personalização (app/modules/gabinete/controller.py) quanto o dashboard
# em si (app/modules/dashboard/controller.py) sempre leem daqui, nunca
# reescrevem a lista cada um do seu jeito. Adicionar um card novo no
# futuro é só adicionar uma linha aqui (nenhuma migration necessária:
# ver Gabinete.dashboard_cards_ativos).
CARDS_DASHBOARD = {
    "urgentes": {"rotulo": "Demandas urgentes", "padrao": True},
    "demandas_hoje": {"rotulo": "Demandas de hoje (prazo vencendo)", "padrao": True},
    "cadastradas_hoje": {"rotulo": "Demandas cadastradas no dia", "padrao": True},
    "atencao_gabinete": {"rotulo": "Atenção do gabinete (atrasadas e prazo próximo)", "padrao": False},
    "demandas_por_status": {"rotulo": "Demandas por status", "padrao": True},
    "aniversariantes": {"rotulo": "Aniversariantes do dia", "padrao": True},
    "proximos_compromissos": {"rotulo": "Próximos compromissos", "padrao": True},
    "atalho_relatorios": {"rotulo": "Atalho para Relatórios", "padrao": False},
    "bloco_notas": {"rotulo": "Bloco de notas do gabinete", "padrao": False},
}

# Todo card aceita escolher um tamanho de exibição (ver Gabinete.
# dashboard_cards_tamanho) — "compacto" sempre impõe um teto de altura
# com rolagem; "padrão" e "expandido" têm efeito por card (ver
# app/templates/dashboard/index.html): num card que hoje já cresce
# livremente com o conteúdo (ex.: Próximos compromissos, Demandas
# cadastradas no dia), os dois continuam sem limite de altura — só
# "compacto" muda alguma coisa ali, de propósito, para nunca esconder um
# compromisso/demanda atrás de uma rolagem sem a pessoa ter escolhido
# isso. Mesma lista de CARDS_DASHBOARD — nenhum card de fora dela.
CARDS_COM_TAMANHO_AJUSTAVEL = list(CARDS_DASHBOARD.keys())
TAMANHOS_CARDS_OPCOES = ["compacto", "padrao", "expandido"]
TAMANHO_CARDS_PADRAO = "padrao"

# Sem 0/O/1/I/L (visualmente ambíguos) — o token é lido/digitado por
# pessoas (URL do futuro módulo de Atendimento ao Cidadão), não só por
# máquina. 32 caracteres ^ 6 posições ≈ 1 bilhão de combinações.
ALFABETO_TOKEN_PUBLICO = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
TAMANHO_TOKEN_PUBLICO = 6


class GabineteService:
    """O Gabinete atual já chega resolvido em ContextoSessao.gabinete (ver
    app/core/contexto.py) — não existe um "listar" aqui de propósito: um
    ADMIN só edita o próprio gabinete, nunca escolhe outro pelo ID.

    Os métodos abaixo com sufixo "_superadmin" (e criar_gabinete_com_admin,
    contadores) são a exceção deliberada: só chamados pelas rotas de
    /superadmin (Depends(exigir_superadmin), nunca exigir_perfil), onde
    enxergar/administrar todos os gabinetes é exatamente o propósito. Não
    reaproveitam nem alteram atualizar() acima, que continua exclusivo do
    ADMIN editando o próprio gabinete."""

    @staticmethod
    def atualizar(
        db: Session, gabinete: Gabinete, nome: str, ativo: bool, email_institucional: str = ""
    ) -> Gabinete:
        nome_normalizado = (nome or "").strip()
        if len(nome_normalizado) < NOME_MINIMO_CARACTERES:
            raise ValueError("Nome do gabinete inválido.")

        if not ativo and gabinete.ativo:
            # Desativar o PRÓPRIO gabinete atualmente selecionado tiraria o
            # acesso de todo mundo (inclusive de quem está fazendo isso)
            # imediatamente, sem nenhuma tela para reverter — só o script
            # de bootstrap/acesso direto ao banco resolveria depois. Mesmo
            # princípio do "não remover o último admin ativo", aplicado ao
            # gabinete em si.
            raise ValueError(
                "Não é possível desativar o gabinete que você está usando agora. "
                "Peça para outro administrador desativá-lo, ou faça isso fora do sistema."
            )

        email_normalizado = (email_institucional or "").strip().lower()
        if email_normalizado and "@" not in email_normalizado:
            raise ValueError("E-mail institucional inválido.")

        gabinete.nome = nome_normalizado
        gabinete.ativo = ativo
        gabinete.email_institucional = email_normalizado or None
        db.commit()
        db.refresh(gabinete)
        return gabinete

    @staticmethod
    def listar_todos(db: Session) -> list[Gabinete]:
        return list(db.scalars(select(Gabinete).order_by(Gabinete.nome)).all())

    @staticmethod
    def obter_por_id(db: Session, gabinete_id: int) -> Gabinete | None:
        return db.get(Gabinete, gabinete_id)

    @staticmethod
    def obter_por_public_token(db: Session, public_token: str) -> Gabinete | None:
        """Único ponto de entrada do módulo público (/cidadao/<token>) —
        nunca aceitar gabinete_id vindo do cliente; o token é a única
        fonte de verdade sobre qual gabinete está sendo atendido. Não
        filtra por `ativo` aqui de propósito: o controller decide o que
        fazer com um gabinete inativo (mesma mensagem genérica de "link
        indisponível" que um token inexistente, para não revelar qual dos
        dois é o caso)."""
        token_normalizado = (public_token or "").strip().upper()
        if not token_normalizado:
            return None
        return db.scalar(select(Gabinete).where(Gabinete.public_token == token_normalizado))

    @staticmethod
    def montar_url_publica(gabinete: Gabinete, base_url_requisicao: str) -> str:
        """URL completa do formulário público deste gabinete
        (/cidadao/<public_token>) — usada pela tela "Link público"
        (app/modules/gabinete/controller.py). Prioriza o domínio
        configurável settings.dominio_publico (produção, ex.:
        "gabinetes360.com.br"); sem ele configurado, cai no host da
        própria requisição atual (ex.: o domínio do Render) — nunca quebra
        por falta de configuração, só troca de aparência quando o domínio
        definitivo for definido. `base_url_requisicao` é sempre
        str(request.base_url) de quem chamou — este método nunca lê
        Request diretamente, para não misturar essa dependência aqui."""
        if settings.dominio_publico_normalizado:
            base = f"https://{settings.dominio_publico_normalizado}"
        else:
            base = base_url_requisicao.rstrip("/")
        return f"{base}/cidadao/{gabinete.public_token}"

    @staticmethod
    def contadores(db: Session, gabinete_id: int) -> dict:
        """Só contagens agregadas — nunca uma consulta que devolva linha de
        eleitor/demanda/agenda em si. É o que mantém o painel do SUPERADMIN
        dentro do isolamento multi-tenant: ele vê "quantos", nunca "quais"."""
        return {
            "usuarios": db.scalar(
                select(func.count())
                .select_from(MembroGabinete)
                .where(MembroGabinete.gabinete_id == gabinete_id, MembroGabinete.ativo.is_(True))
            )
            or 0,
            "eleitores": db.scalar(
                select(func.count()).select_from(Eleitor).where(Eleitor.gabinete_id == gabinete_id)
            )
            or 0,
            "demandas": db.scalar(
                select(func.count()).select_from(Demanda).where(Demanda.gabinete_id == gabinete_id)
            )
            or 0,
            "agenda": db.scalar(
                select(func.count()).select_from(Agenda).where(Agenda.gabinete_id == gabinete_id)
            )
            or 0,
        }

    @staticmethod
    def _gerar_public_token_unico(db: Session) -> str:
        """secrets.choice (não random.choice) — precisa ser
        criptograficamente imprevisível, é a única credencial da URL
        pública do gabinete. Colisão é praticamente impossível (~1 bilhão
        de combinações), mas o laço confere unicidade no banco mesmo
        assim, nunca confia só na aleatoriedade."""
        for _ in range(10):
            token = "".join(
                secrets.choice(ALFABETO_TOKEN_PUBLICO) for _ in range(TAMANHO_TOKEN_PUBLICO)
            )
            if db.scalar(select(Gabinete).where(Gabinete.public_token == token)) is None:
                return token
        raise RuntimeError("Não foi possível gerar um public_token único.")

    @staticmethod
    def criar_gabinete_com_admin(
        db: Session,
        nome_gabinete: str,
        responsavel: str | None,
        nome_admin: str,
        email_admin: str,
        senha_admin: str,
    ) -> Gabinete:
        """Cria gabinete + usuário ADMIN + vínculo + as 13 categorias
        oficiais numa única transação — se qualquer etapa falhar, tudo é
        desfeito (nenhum commit acontece até o fim), nunca sobra um
        gabinete pela metade. Não reaproveita
        MigrationService.semear_categorias_para_gabinete() de propósito:
        aquele método abre sua própria Session (outra transação, outro
        commit) — incompatível com a garantia de tudo-ou-nada exigida
        aqui. Espelha exatamente a mesma lista de categorias
        (demanda_service.CATEGORIAS), só que dentro da mesma transação do
        gabinete/admin sendo criados."""
        nome_gabinete_normalizado = (nome_gabinete or "").strip()
        if len(nome_gabinete_normalizado) < NOME_MINIMO_CARACTERES:
            raise ValueError("Nome do gabinete inválido.")

        responsavel_normalizado = (responsavel or "").strip() or None

        nome_admin_normalizado = (nome_admin or "").strip()
        if len(nome_admin_normalizado) < NOME_MINIMO_CARACTERES:
            raise ValueError("Nome do administrador inválido.")

        email_normalizado = (email_admin or "").strip().lower()
        if "@" not in email_normalizado:
            raise ValueError("E-mail do administrador inválido.")

        if len(senha_admin or "") < SENHA_MINIMO_CARACTERES:
            raise ValueError(f"Senha muito curta — mínimo {SENHA_MINIMO_CARACTERES} caracteres.")

        if db.scalar(select(Usuario).where(Usuario.email == email_normalizado)) is not None:
            raise ValueError("Já existe um usuário com este e-mail.")

        try:
            hoje = hoje_operacional()
            gabinete = Gabinete(
                nome=nome_gabinete_normalizado,
                responsavel=responsavel_normalizado,
                ativo=True,
                public_token=GabineteService._gerar_public_token_unico(db),
                # Todo gabinete novo começa em degustação — ver Fase 1
                # (controle de validade/assinatura). Isso é distinto de
                # `ativo` acima: um gabinete em TRIAL vencido continua
                # ativo=True, só perde acesso pela checagem de validade em
                # app/core/contexto.py, nunca por este campo.
                status_assinatura="TRIAL",
                plano=None,
                assinatura_inicio=hoje,
                assinatura_vencimento=hoje + timedelta(days=DIAS_TRIAL_PADRAO),
            )
            db.add(gabinete)
            db.flush()

            usuario = Usuario(
                nome=nome_admin_normalizado,
                email=email_normalizado,
                senha_hash=gerar_hash_senha(senha_admin),
                ativo=True,
            )
            db.add(usuario)
            db.flush()

            membro = MembroGabinete(
                usuario_id=usuario.id, gabinete_id=gabinete.id, perfil="ADMIN", ativo=True
            )
            db.add(membro)

            for nome_categoria in CATEGORIAS:
                db.add(Categoria(gabinete_id=gabinete.id, nome=nome_categoria, ativo=True))

            db.commit()
        except Exception:
            db.rollback()
            raise

        db.refresh(gabinete)
        return gabinete

    @staticmethod
    def atualizar_superadmin(
        db: Session,
        gabinete: Gabinete,
        nome: str,
        responsavel: str | None,
        ativo: bool,
        email_institucional: str = "",
    ) -> Gabinete:
        """Edição pelo SUPERADMIN — sem a trava de "não desativar o
        gabinete que você está usando agora" de atualizar(): o SUPERADMIN
        nunca "está usando" nenhum gabinete (não tem MembroGabinete), então
        essa trava não se aplica e desativar qualquer gabinete daqui é
        sempre permitido."""
        nome_normalizado = (nome or "").strip()
        if len(nome_normalizado) < NOME_MINIMO_CARACTERES:
            raise ValueError("Nome do gabinete inválido.")

        email_normalizado = (email_institucional or "").strip().lower()
        if email_normalizado and "@" not in email_normalizado:
            raise ValueError("E-mail institucional inválido.")

        gabinete.nome = nome_normalizado
        gabinete.responsavel = (responsavel or "").strip() or None
        gabinete.ativo = ativo
        gabinete.email_institucional = email_normalizado or None
        db.commit()
        db.refresh(gabinete)
        return gabinete

    @staticmethod
    def atualizar_assinatura_superadmin(
        db: Session,
        gabinete: Gabinete,
        status_assinatura: str,
        plano: str | None,
        assinatura_inicio: date,
        assinatura_vencimento: date,
    ) -> Gabinete:
        """Ajuste manual de validade/assinatura (Fase 1) — para testes e
        operação provisória enquanto o fluxo de pagamento
        (app/modules/assinatura) ainda não existe de fato. Deliberadamente
        separado de atualizar_superadmin() acima: são duas preocupações
        independentes (dados cadastrais do gabinete vs. validade da
        assinatura), cada uma editável sem depender da outra."""
        if status_assinatura not in STATUS_ASSINATURA_OPCOES:
            raise ValueError("Status de assinatura inválido.")

        plano_normalizado = (plano or "").strip().upper() or None
        if plano_normalizado and plano_normalizado not in PLANO_OPCOES:
            raise ValueError("Plano inválido.")

        if assinatura_vencimento < assinatura_inicio:
            raise ValueError("A data de vencimento não pode ser anterior à data de início.")

        gabinete.status_assinatura = status_assinatura
        gabinete.plano = plano_normalizado
        gabinete.assinatura_inicio = assinatura_inicio
        gabinete.assinatura_vencimento = assinatura_vencimento
        db.commit()
        db.refresh(gabinete)
        return gabinete

    @staticmethod
    def registrar_envio_diario(db: Session, gabinete_id: int, data: date) -> None:
        """Marca que o e-mail diário deste gabinete, para esta data, já foi
        enviado com sucesso — ver Gabinete.ultimo_email_diario_data. Só deve
        ser chamado DEPOIS do SMTP confirmar o envio (nunca antes), para que
        uma falha no meio do caminho deixe uma nova tentativa possível no
        mesmo dia."""
        gabinete = db.get(Gabinete, gabinete_id)
        if gabinete is None:
            return
        gabinete.ultimo_email_diario_data = data
        db.commit()

    @staticmethod
    def ja_enviou_diario_hoje(db: Session, gabinete_id: int, data: date) -> bool:
        gabinete = db.get(Gabinete, gabinete_id)
        return gabinete is not None and gabinete.ultimo_email_diario_data == data

    @staticmethod
    def obter_cards_dashboard(gabinete: Gabinete) -> dict[str, bool]:
        """Sempre devolve TODAS as chaves de CARDS_DASHBOARD (nunca só as
        que o gabinete já salvou) — um card adicionado depois que este
        gabinete configurou a tela pela última vez aparece com o próprio
        padrão dele, nunca ausente/quebrando o template. JSON salvo
        corrompido/inválido é tratado como "nenhuma escolha feita ainda"
        (cai nos padrões), nunca um erro 500."""
        salvo: dict = {}
        if gabinete.dashboard_cards_ativos:
            try:
                salvo = json.loads(gabinete.dashboard_cards_ativos)
            except (TypeError, ValueError):
                salvo = {}
        return {
            chave: bool(salvo[chave]) if chave in salvo else info["padrao"]
            for chave, info in CARDS_DASHBOARD.items()
        }

    @staticmethod
    def atualizar_cards_dashboard(db: Session, gabinete: Gabinete, cards_ativos: dict[str, bool]) -> Gabinete:
        """Só grava as chaves conhecidas em CARDS_DASHBOARD — nunca uma
        chave arbitrária vinda do formulário, mesmo que o HTML sempre
        envie exatamente essas (defesa contra um POST montado à mão)."""
        cards_validos = {chave: bool(cards_ativos.get(chave, False)) for chave in CARDS_DASHBOARD}
        gabinete.dashboard_cards_ativos = json.dumps(cards_validos)
        db.commit()
        db.refresh(gabinete)
        return gabinete

    @staticmethod
    def obter_tamanhos_cards_dashboard(gabinete: Gabinete) -> dict[str, str]:
        """Mesmo espírito de obter_cards_dashboard: sempre devolve as
        chaves de CARDS_COM_TAMANHO_AJUSTAVEL, nunca ausentes; um valor
        salvo desconhecido (JSON corrompido ou editado à mão) cai no
        padrão, nunca quebra o template."""
        salvo: dict = {}
        if gabinete.dashboard_cards_tamanho:
            try:
                salvo = json.loads(gabinete.dashboard_cards_tamanho)
            except (TypeError, ValueError):
                salvo = {}
        return {
            chave: salvo[chave] if salvo.get(chave) in TAMANHOS_CARDS_OPCOES else TAMANHO_CARDS_PADRAO
            for chave in CARDS_COM_TAMANHO_AJUSTAVEL
        }

    @staticmethod
    def atualizar_tamanhos_cards_dashboard(
        db: Session, gabinete: Gabinete, tamanhos: dict[str, str]
    ) -> Gabinete:
        """Só grava as chaves de CARDS_COM_TAMANHO_AJUSTAVEL, e só com um
        dos valores de TAMANHOS_CARDS_OPCOES — qualquer outra coisa
        (campo ausente, valor inventado num POST montado à mão) vira o
        padrão, nunca um erro."""
        tamanhos_validos = {
            chave: tamanhos.get(chave) if tamanhos.get(chave) in TAMANHOS_CARDS_OPCOES else TAMANHO_CARDS_PADRAO
            for chave in CARDS_COM_TAMANHO_AJUSTAVEL
        }
        gabinete.dashboard_cards_tamanho = json.dumps(tamanhos_validos)
        db.commit()
        db.refresh(gabinete)
        return gabinete

    @staticmethod
    def atualizar_nota_dashboard(
        db: Session, gabinete: Gabinete, conteudo: str, usuario_id: int
    ) -> Gabinete:
        """Nota única por gabinete (não por usuário) — qualquer membro
        autenticado pode substituir o conteúdo; só registra quem/quando
        foi a última alteração, nunca um histórico de versões."""
        gabinete.nota_dashboard = (conteudo or "").strip() or None
        gabinete.nota_dashboard_atualizada_em = agora_operacional()
        gabinete.nota_dashboard_atualizado_por_id = usuario_id
        db.commit()
        db.refresh(gabinete)
        return gabinete

    @staticmethod
    def conectar_google_calendar(
        db: Session, gabinete: Gabinete, refresh_token: str, email: str | None, usuario_id: int
    ) -> Gabinete:
        """Conexão por gabinete (não por usuário) — ver docstring de
        Gabinete.google_calendar_refresh_token. Reconectar (ex.: trocar
        para outra conta Google) simplesmente sobrescreve os quatro
        campos; nunca mantém o token antigo junto."""
        gabinete.google_calendar_refresh_token = refresh_token
        gabinete.google_calendar_email = email
        gabinete.google_calendar_conectado_em = agora_operacional()
        gabinete.google_calendar_conectado_por_id = usuario_id
        db.commit()
        db.refresh(gabinete)
        return gabinete

    @staticmethod
    def desconectar_google_calendar(db: Session, gabinete: Gabinete) -> Gabinete:
        gabinete.google_calendar_refresh_token = None
        gabinete.google_calendar_email = None
        gabinete.google_calendar_conectado_em = None
        gabinete.google_calendar_conectado_por_id = None
        db.commit()
        db.refresh(gabinete)
        return gabinete

    @staticmethod
    def atualizar_mensagens_whatsapp(
        db: Session, gabinete: Gabinete, mensagem_aniversario: str, mensagem_demanda: str
    ) -> Gabinete:
        """Texto em branco = volta a usar o padrão (nunca salva string
        vazia — ver Gabinete.mensagem_whatsapp_*). Exige que os
        placeholders essenciais continuem presentes (ver
        WhatsappLinkService.PLACEHOLDERS_*_OBRIGATORIOS) — sem isso a
        mensagem perderia informação essencial (ex.: nome do eleitor) sem
        nenhum aviso até alguém notar no WhatsApp."""
        mensagem_aniversario = (mensagem_aniversario or "").strip()
        mensagem_demanda = (mensagem_demanda or "").strip()

        if mensagem_aniversario:
            faltando = [
                chave
                for chave in WhatsappLinkService.PLACEHOLDERS_ANIVERSARIO_OBRIGATORIOS
                if chave not in mensagem_aniversario
            ]
            if faltando:
                raise ValueError(
                    f"A mensagem de aniversário precisa conter {', '.join(faltando)}."
                )

        if mensagem_demanda:
            faltando = [
                chave
                for chave in WhatsappLinkService.PLACEHOLDERS_DEMANDA_OBRIGATORIOS
                if chave not in mensagem_demanda
            ]
            if faltando:
                raise ValueError(
                    f"A mensagem de andamento da demanda precisa conter {', '.join(faltando)}."
                )

        gabinete.mensagem_whatsapp_aniversario = mensagem_aniversario or None
        gabinete.mensagem_whatsapp_demanda = mensagem_demanda or None
        db.commit()
        db.refresh(gabinete)
        return gabinete
