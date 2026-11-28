import re
from urllib.parse import quote

from app.models.gabinete import Gabinete

DDI_BRASIL = "55"

# Escritos como escape \UXXXXXXXX (não como o glifo colado no arquivo) de
# propósito: são caracteres fora do BMP (4 bytes em UTF-8), o ponto do
# texto mais exposto a corrupção ao passar por edição/terminal/checkout
# no meio do caminho (bundle -> Windows -> git) — mesmo cuidado de
# app/modules/dashboard/controller.py (EMOJI_FESTA/EMOJI_BOLO, de onde
# este texto padrão veio).
_EMOJI_FESTA = "\U0001F389"  # 🎉
_EMOJI_BOLO = "\U0001F382"  # 🎂


class WhatsappLinkService:
    """Só gera o link https://wa.me/... com a mensagem pré-preenchida — nunca
    envia nada sozinho (não existe API/token/automação aqui, de propósito:
    ver a decisão de arquitetura desta etapa). O usuário sempre precisa
    clicar em "Enviar" dentro do WhatsApp.

    As mensagens de aniversário e de andamento de demanda são
    personalizáveis por gabinete (ver Gabinete.mensagem_whatsapp_* e
    Configurações > Gabinete > Mensagens do WhatsApp) — texto livre com
    placeholders ({nome}, {gabinete}, {protocolo}, {titulo}, {status}),
    substituídos por .replace() simples (nunca .format()/str.Template):
    um "{" perdido ou um placeholder desconhecido digitado pelo usuário
    nunca derruba a geração da mensagem, só fica como texto literal."""

    # Mesmo texto que já existia hardcoded antes desta personalização
    # (um gabinete que nunca mexe nas configurações continua recebendo
    # exatamente a mesma mensagem de sempre).
    MENSAGEM_ANIVERSARIO_PADRAO = (
        "Olá, {nome}! " + _EMOJI_FESTA + "\n"
        "Em nome do {gabinete}, desejamos a você um feliz aniversário! "
        "Que este novo ciclo seja repleto de saúde, paz e realizações. "
        "Um grande abraço! " + _EMOJI_BOLO
    )
    MENSAGEM_DEMANDA_PADRAO = (
        "Olá, {nome}. Aqui é do {gabinete}.\n\n"
        "Recebemos sua solicitação registrada sob o protocolo #{protocolo}.\n\n"
        "Assunto: {titulo}\n\n"
        "Sua demanda está atualmente com o status: {status}.\n\n"
        "Estamos acompanhando sua solicitação."
    )

    # Únicos placeholders reconhecidos/substituídos — qualquer outro
    # "{algo}" digitado pelo usuário permanece literal na mensagem final
    # (ver _substituir acima). GabineteService.atualizar_mensagens_whatsapp
    # exige que PELO MENOS estes apareçam no texto salvo (sem eles, a
    # mensagem perderia informação essencial para o destinatário).
    PLACEHOLDERS_ANIVERSARIO_OBRIGATORIOS = ("{nome}",)
    PLACEHOLDERS_DEMANDA_OBRIGATORIOS = ("{nome}", "{protocolo}", "{status}")

    @staticmethod
    def normalizar_telefone(telefone_bruto: str | None) -> str | None:
        """Remove máscara (espaços, parênteses, hífen etc.) e adiciona o DDI
        55 quando ausente. Retorna None se não sobrar um número plausível
        (DDD + número, 10 ou 11 dígitos, ou já com o DDI = 12/13 dígitos).

        Alguns cadastros reais têm mais de um telefone concatenado no mesmo
        campo (ex.: "(32) 9992-81207, (32) 9993-56940" — já visto na
        importação real, ver comentário em app/models/eleitor.py). Aqui só o
        PRIMEIRO número da string é considerado — o e-mail nunca tenta
        adivinhar qual dos vários é o WhatsApp certo.
        """
        if not telefone_bruto:
            return None

        primeiro_numero = telefone_bruto.split(",")[0].split(";")[0]
        digitos = re.sub(r"\D", "", primeiro_numero)
        if not digitos:
            return None

        if digitos.startswith(DDI_BRASIL) and len(digitos) in (12, 13):
            return digitos
        if len(digitos) in (10, 11):
            return DDI_BRASIL + digitos
        return None

    @staticmethod
    def gerar_link(telefone_bruto: str | None, mensagem: str) -> str | None:
        """None se o telefone não for válido — o chamador decide o que
        mostrar nesse caso (ex.: só a mensagem, sem botão)."""
        numero = WhatsappLinkService.normalizar_telefone(telefone_bruto)
        if numero is None:
            return None
        return f"https://wa.me/{numero}?text={quote(mensagem)}"

    @staticmethod
    def _primeiro_nome(nome_eleitor: str) -> str:
        return (nome_eleitor or "").strip().split(" ")[0] or nome_eleitor

    @staticmethod
    def _identificacao_gabinete(gabinete: Gabinete) -> str:
        return gabinete.responsavel or gabinete.nome

    @staticmethod
    def _substituir(template: str, valores: dict[str, str]) -> str:
        """.replace() encadeado, nunca .format()/string.Template — um
        "{" solto ou um placeholder desconhecido no texto salvo pelo
        usuário (ver GabineteService.atualizar_mensagens_whatsapp) nunca
        levanta exceção, só fica como texto literal na mensagem final."""
        mensagem = template
        for chave, valor in valores.items():
            mensagem = mensagem.replace(chave, valor)
        return mensagem

    @staticmethod
    def montar_mensagem_aniversario(gabinete: Gabinete, nome_eleitor: str) -> str:
        """Mensagem pré-preenchida de aniversário — compartilhada pelo
        botão do dashboard (app/modules/dashboard/controller.py) e pelo
        e-mail diário (app/services/daily_email_service.py): único lugar
        que monta este texto, nunca duas versões que podem divergir.
        Usa o template personalizado do gabinete quando existir (ver
        Gabinete.mensagem_whatsapp_aniversario), senão o padrão."""
        template = gabinete.mensagem_whatsapp_aniversario or WhatsappLinkService.MENSAGEM_ANIVERSARIO_PADRAO
        return WhatsappLinkService._substituir(
            template,
            {
                "{nome}": WhatsappLinkService._primeiro_nome(nome_eleitor),
                "{gabinete}": WhatsappLinkService._identificacao_gabinete(gabinete),
            },
        )

    @staticmethod
    def montar_mensagem_demanda(
        gabinete: Gabinete, nome_eleitor: str, demanda_id: int, titulo: str, status: str
    ) -> str:
        """Mensagem pré-preenchida para a tela de visualização de demanda
        (app/modules/demandas/controller.py) — só o texto; o link em si
        continua sendo gerado por gerar_link() acima, sem duplicar
        normalização de telefone nem nenhuma outra lógica deste serviço.
        Usa o template personalizado do gabinete quando existir (ver
        Gabinete.mensagem_whatsapp_demanda), senão o padrão.

        Usa só campos que realmente existem em Demanda/Eleitor
        (protocolo = Demanda.id, título, status) — nunca CPF, endereço
        completo ou qualquer outro dado sensível além do necessário para
        o cidadão reconhecer a própria solicitação. O SIGAB nunca envia
        isto sozinho: é só o texto que aparece pronto dentro do WhatsApp,
        para o usuário do gabinete revisar e decidir se envia."""
        template = gabinete.mensagem_whatsapp_demanda or WhatsappLinkService.MENSAGEM_DEMANDA_PADRAO
        return WhatsappLinkService._substituir(
            template,
            {
                "{nome}": WhatsappLinkService._primeiro_nome(nome_eleitor),
                "{gabinete}": WhatsappLinkService._identificacao_gabinete(gabinete),
                "{protocolo}": str(demanda_id),
                "{titulo}": titulo,
                "{status}": status,
            },
        )
