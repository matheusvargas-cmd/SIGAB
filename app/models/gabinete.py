from datetime import datetime

from sqlalchemy import Boolean, Column, Date, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import relationship

from app.core.database import Base
from app.core.tempo import hoje_operacional

# Vocabulário do próprio schema (mesmo espírito de PERFIS_OPCOES em
# membro_gabinete.py e STATUS_OPCOES em demanda_service.py) — status da
# ASSINATURA, distinto e independente de Gabinete.ativo (controle
# administrativo do SUPERADMIN, nunca alterado por nada relacionado a
# validade/cobrança). TRIAL: período de degustação inicial, sem plano
# escolhido ainda. ATIVO: assinatura contratada (mensal ou anual). A
# validade em si nunca é um terceiro valor de status — é sempre calculada
# comparando assinatura_vencimento com a data de hoje (ver propriedade
# assinatura_vencida abaixo), então TRIAL e ATIVO podem estar dentro ou
# fora da validade.
STATUS_ASSINATURA_OPCOES = ["TRIAL", "ATIVO"]

# Preços vigentes (Fase 1 — sem gateway de pagamento ainda, ver
# app/modules/assinatura). Mesmos valores exibidos na landing page
# (app/templates/landing/index.html) — qualquer mudança de preço deve
# atualizar os dois lugares.
PLANO_OPCOES = ["MENSAL", "ANUAL"]

DIAS_TRIAL_PADRAO = 7


class Gabinete(Base):
    """Um mandato/gabinete usando o SIGAB. Todo dado de negócio (Eleitor,
    Demanda, Agenda, Categoria, Subcategoria) pertence a um Gabinete —
    isolamento multi-tenant por coluna gabinete_id, banco compartilhado
    (ver documento de arquitetura, seção 8: isolamento por gabinete)."""

    __tablename__ = "gabinetes"

    id = Column(Integer, primary_key=True)
    nome = Column(String(150), nullable=False)

    # Nome do vereador/responsável pelo gabinete — opcional, usado pelo
    # SUPERADMIN para diferenciar gabinetes na listagem global (o nome do
    # gabinete sozinho nem sempre deixa isso claro). Não afeta nenhuma
    # regra de negócio nem isolamento multi-tenant.
    responsavel = Column(String(150), nullable=True)

    ativo = Column(Boolean, nullable=False, default=True)
    criado_em = Column(DateTime, default=datetime.utcnow)

    # E-mail institucional do gabinete (compartilhado pela equipe) —
    # distinto do e-mail individual de login de cada Usuario. Usado hoje só
    # pelo e-mail diário (app/services/daily_email_service.py). Nullable:
    # gabinete sem e-mail configurado simplesmente não recebe o diário
    # ainda, nunca é erro.
    email_institucional = Column(String(150), nullable=True)

    # Data (America/Sao_Paulo) do último e-mail diário enviado com sucesso
    # para este gabinete — só isso, não um histórico. É a trava de
    # idempotência do DailyEmailService: só grava depois do SMTP confirmar
    # o envio, então uma tentativa que falhou no meio pode ser refeita no
    # mesmo dia sem duplicar.
    ultimo_email_diario_data = Column(Date, nullable=True)

    # Identificador público do gabinete para o futuro módulo de Atendimento
    # ao Cidadão (/cidadao/<token>) — 6 caracteres alfanuméricos, gerado
    # criptograficamente (ver GabineteService._gerar_public_token), nunca o
    # id numérico do gabinete: expor o id permitiria adivinhar/varrer
    # gabinetes sequencialmente, o token não. Não concede nenhum acesso à
    # área administrativa por si só — é só "qual gabinete", igual a uma URL
    # curta. Nenhuma rota pública é criada nesta fase; a coluna existe só
    # para já ter todo gabinete (existente e futuro) com um token estável.
    public_token = Column(String(6), nullable=False, unique=True, index=True)

    # Controle de validade/assinatura (Fase 1) — inteiramente independente
    # de `ativo` acima: `ativo` é a chave administrativa do SUPERADMIN
    # (gabinete existe mas está desligado), enquanto os campos abaixo só
    # decidem se o gabinete pode operar por já ter (ou não) uma assinatura
    # válida. Um gabinete pode estar ativo=True e mesmo assim vencido — ou
    # ativo=False e em dia; as duas checagens não se substituem, ver
    # app/core/contexto.py:obter_contexto_atual.
    status_assinatura = Column(String(20), nullable=False, default="TRIAL")

    # None enquanto em TRIAL (ainda não escolheu plano); MENSAL ou ANUAL
    # a partir da primeira assinatura contratada (mesmo depois de vencida
    # — mantém o registro de qual era o último plano, para a página de
    # renovação já vir com a opção mais provável destacada).
    plano = Column(String(20), nullable=True)

    assinatura_inicio = Column(Date, nullable=False, default=hoje_operacional)
    assinatura_vencimento = Column(Date, nullable=False)

    # Identificadores externos da Fase 2 (integração de pagamentos com o
    # Asaas, ver app/services/asaas_service.py) — só isso, nenhum dado de
    # cartão/pagamento é armazenado aqui. status_assinatura/plano/
    # assinatura_inicio/assinatura_vencimento acima continuam sendo a
    # ÚNICA fonte de verdade sobre validade; estes três campos servem
    # apenas para o SIGAB conseguir *localizar* o cliente/checkout
    # correspondente no Asaas (criar sem duplicar, dar suporte,
    # conciliar) — nunca para decidir se o gabinete está liberado.
    asaas_customer_id = Column(String(64), nullable=True)
    asaas_subscription_id = Column(String(64), nullable=True)
    asaas_checkout_id = Column(String(64), nullable=True)

    # Personalização do dashboard: quais cards este gabinete decidiu
    # exibir na tela inicial — texto JSON ({"chave_do_card": bool, ...}),
    # nunca uma coluna booleana por card (evitaria uma migration toda vez
    # que um card novo é criado). Nulo = "nenhuma escolha feita ainda":
    # GabineteService.obter_cards_dashboard sempre mescla com os padrões
    # (ver DASHBOARD_CARDS_PADRAO), nunca lê esta coluna diretamente em
    # nenhum outro lugar do sistema.
    dashboard_cards_ativos = Column(Text, nullable=True)

    # Tamanho (altura) de exibição dos cards que suportam esse ajuste —
    # mesmo espírito de dashboard_cards_ativos (texto JSON
    # {"chave_do_card": "compacto"|"padrao"|"expandido", ...}, nulo =
    # nenhuma escolha feita, todos no padrão). Só os cards cujo conteúdo
    # pode crescer bastante (bloco de notas, aniversariantes, demandas
    # por status) têm essa opção — ver GabineteService.
    # CARDS_COM_TAMANHO_AJUSTAVEL; os demais sempre acompanham o próprio
    # conteúdo, sem limite de altura.
    dashboard_cards_tamanho = Column(Text, nullable=True)

    # Bloco de notas do dashboard — um único texto POR GABINETE (não por
    # usuário): qualquer membro vê e pode substituir o conteúdo, serve
    # como recado da equipe (ex.: avisos entre turnos). Nunca um
    # histórico de versões, só o estado atual + quem/quando foi a última
    # alteração, para dar transparência sem precisar de uma tabela nova.
    nota_dashboard = Column(Text, nullable=True)
    nota_dashboard_atualizada_em = Column(DateTime, nullable=True)
    nota_dashboard_atualizado_por_id = Column(Integer, ForeignKey("usuarios.id"), nullable=True)
    nota_dashboard_atualizado_por = relationship(
        "Usuario", foreign_keys=[nota_dashboard_atualizado_por_id]
    )

    # Integração Google Agenda (mão única: só SIGAB -> Google, por clique —
    # ver app/services/google_calendar_service.py). Conexão POR GABINETE
    # (nunca por usuário): a agenda do vereador é compartilhada com toda a
    # equipe, então uma única conta Google conectada aqui vale para
    # qualquer membro que clicar em "Enviar pro Google Agenda". Nulo =
    # gabinete ainda não conectou nenhuma conta. google_calendar_email é
    # só exibição (qual conta está conectada) — nunca usado para decidir
    # nada, só google_calendar_refresh_token importa para a integração
    # funcionar. O refresh_token nunca expira sozinho (só se revogado pelo
    # usuário no Google ou por troca de senha) — por isso não guardamos
    # access_token/expiração aqui: cada envio troca o refresh_token por um
    # access_token novo na hora (ver GoogleCalendarService.
    # _obter_access_token), nunca cacheado.
    google_calendar_refresh_token = Column(Text, nullable=True)
    google_calendar_email = Column(String(150), nullable=True)
    google_calendar_conectado_em = Column(DateTime, nullable=True)
    google_calendar_conectado_por_id = Column(Integer, ForeignKey("usuarios.id"), nullable=True)
    google_calendar_conectado_por = relationship(
        "Usuario", foreign_keys=[google_calendar_conectado_por_id]
    )

    @property
    def google_calendar_conectado(self) -> bool:
        return bool(self.google_calendar_refresh_token)

    # Mensagens padrão pré-preenchidas nos links do WhatsApp (aniversário e
    # andamento de demanda — ver app/services/whatsapp_link_service.py).
    # Nulo = gabinete nunca personalizou, usa o texto padrão embutido no
    # serviço (WhatsappLinkService.MENSAGEM_*_PADRAO) — nunca uma string
    # vazia salva aqui "sem querer" apaga a mensagem; ver
    # GabineteService.atualizar_mensagens_whatsapp. Por gabinete (não por
    # usuário): qualquer membro da equipe que mandar essas mensagens usa o
    # mesmo texto configurado.
    mensagem_whatsapp_aniversario = Column(Text, nullable=True)
    mensagem_whatsapp_demanda = Column(Text, nullable=True)

    @property
    def assinatura_vencida(self) -> bool:
        """Única fonte de verdade sobre "venceu ou não" — nunca um terceiro
        valor de status_assinatura armazenado no banco (que exigiria manter
        dois lugares sincronizados). Comparação simples de data no fuso
        operacional (America/Sao_Paulo, ver app/core/tempo.py) — nunca no
        fuso do servidor: o gabinete continua funcionando normalmente até
        o fim do dia de vencimento *em Brasília*, mesmo que o servidor já
        esteja em UTC no dia seguinte."""
        return hoje_operacional() > self.assinatura_vencimento
