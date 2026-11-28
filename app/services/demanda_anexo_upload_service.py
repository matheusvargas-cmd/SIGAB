"""Validação dos documentos anexados a uma Demanda pela equipe interna
(botão "Anexar documento" em app/modules/demandas/controller.py) —
distinto de app/services/anexo_imagem_service.py (fotos do atendimento
PÚBLICO, que sempre reprocessa/redimensiona/converte para WebP por vir de
qualquer cidadão anônimo, sem controle de quem está do outro lado). Aqui
quem envia já está autenticado no gabinete, então o arquivo é gravado
exatamente como enviado — nunca reprocessado: preserva a fidelidade de um
PDF de protocolo ou de uma foto de documento oficial. Mesmo assim, o
CONTEÚDO real do arquivo é sempre validado (nunca só a extensão do nome
nem o Content-Type que o navegador declarou) antes de qualquer upload
para o R2.

Limite — poucos documentos por demanda, nunca uma galeria (ajustável
conforme o uso real, ver conversa com o cliente): no máximo
MAX_ANEXOS_POR_DEMANDA por demanda, cumulativo entre todos os envios já
feitos (contado contra o banco, não só contra o que vem nesta mesma
requisição) — compatível com umas 3 fotos ou 3 PDFs de tamanho comum.
Mesmos limites de tamanho por arquivo do atendimento público (5 MB),
total um pouco maior pensado para documentos (20 MB)."""

import io
import re
import uuid
from dataclasses import dataclass

from fastapi import UploadFile
from PIL import Image

MAX_ANEXOS_POR_DEMANDA = 3
MAX_BYTES_POR_ANEXO = 5 * 1024 * 1024
MAX_BYTES_TOTAL_POR_DEMANDA = 20 * 1024 * 1024

# Mesma guarda contra decompression bomb de anexo_imagem_service.py — só
# valida que a imagem é decodificável dentro de um limite seguro de
# pixels, nunca redimensiona/reprocessa o conteúdo real.
MAX_PIXELS = 40_000_000

FORMATOS_IMAGEM_ACEITOS = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}
EXTENSAO_POR_MIME = {
    "image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "application/pdf": "pdf",
}

ERRO_QUANTIDADE = f"Esta demanda já tem o máximo de {MAX_ANEXOS_POR_DEMANDA} anexos."
ERRO_TAMANHO_INDIVIDUAL = "Cada arquivo pode ter no máximo 5 MB."
ERRO_TAMANHO_TOTAL = "Os anexos desta demanda não podem ultrapassar 20 MB no total."
ERRO_TIPO_INVALIDO = "Só é possível anexar arquivos PDF, JPEG, PNG ou WebP."


@dataclass
class AnexoProcessado:
    conteudo: bytes
    mime_type: str
    tamanho_bytes: int
    nome_original: str
    extensao: str


def _sanitizar_nome_original(nome: str) -> str:
    """Guardado só como metadado em DemandaAnexo.nome_original — nunca
    usado para montar a storage_key (sempre um uuid4 aleatório, ver
    gerar_storage_key). Mesmo tratamento de
    anexo_imagem_service._sanitizar_nome_original."""
    nome = (nome or "").strip()
    nome = nome.replace("\\", "/").split("/")[-1]
    nome = re.sub(r"[^A-Za-z0-9 ._-]", "_", nome)
    nome = nome.strip(" ._") or "documento"
    return nome[:150]


def _detectar_tipo(conteudo: bytes) -> tuple[str, str]:
    """Detecta o tipo real pelo conteúdo do arquivo (nunca pela extensão
    do nome nem pelo Content-Type que o navegador declarou). Devolve
    (mime_type, extensão). Levanta ValueError (ERRO_TIPO_INVALIDO) para
    qualquer coisa que não seja PDF nem uma das imagens aceitas."""
    if conteudo[:5] == b"%PDF-":
        return "application/pdf", "pdf"

    try:
        verificacao = Image.open(io.BytesIO(conteudo))
        verificacao.verify()
    except Exception:
        raise ValueError(ERRO_TIPO_INVALIDO)

    # Reabre: verify() invalida o objeto Image para qualquer uso seguinte.
    imagem = Image.open(io.BytesIO(conteudo))
    if imagem.format not in FORMATOS_IMAGEM_ACEITOS:
        raise ValueError(ERRO_TIPO_INVALIDO)
    if imagem.width * imagem.height > MAX_PIXELS:
        raise ValueError(ERRO_TIPO_INVALIDO)

    mime_type = FORMATOS_IMAGEM_ACEITOS[imagem.format]
    return mime_type, EXTENSAO_POR_MIME[mime_type]


def validar_novos_anexos(
    arquivos: list[UploadFile], quantidade_existente: int, bytes_existentes: int
) -> list[AnexoProcessado]:
    """Lê e valida todos os arquivos (quantidade, tamanho, conteúdo real)
    sem nenhum efeito colateral em banco/storage — só depois disso o
    chamador sobe de fato para o R2 e cria os registros de DemandaAnexo
    (ver app/modules/demandas/controller.py). quantidade_existente/
    bytes_existentes vêm de uma consulta fresca ao banco feita pelo
    chamador — nunca confiar em um valor antigo, a demanda pode ter
    recebido anexos de outra aba/sessão entre a abertura da tela e este
    envio. Levanta ValueError com uma das mensagens amigáveis acima;
    nunca deixa passar um arquivo que não seja de fato PDF/JPEG/PNG/WebP
    decodificável."""
    arquivos_validos = [
        arquivo for arquivo in arquivos if arquivo is not None and (arquivo.filename or "").strip()
    ]
    if not arquivos_validos:
        return []

    if quantidade_existente + len(arquivos_validos) > MAX_ANEXOS_POR_DEMANDA:
        raise ValueError(ERRO_QUANTIDADE)

    total_bytes = bytes_existentes
    processados = []
    for arquivo in arquivos_validos:
        conteudo = arquivo.file.read()
        if not conteudo:
            continue
        if len(conteudo) > MAX_BYTES_POR_ANEXO:
            raise ValueError(ERRO_TAMANHO_INDIVIDUAL)
        total_bytes += len(conteudo)
        if total_bytes > MAX_BYTES_TOTAL_POR_DEMANDA:
            raise ValueError(ERRO_TAMANHO_TOTAL)

        mime_type, extensao = _detectar_tipo(conteudo)
        processados.append(
            AnexoProcessado(
                conteudo=conteudo,
                mime_type=mime_type,
                tamanho_bytes=len(conteudo),
                nome_original=_sanitizar_nome_original(arquivo.filename),
                extensao=extensao,
            )
        )
    return processados


def gerar_storage_key(gabinete_id: int, demanda_id: int, extensao: str) -> str:
    """Chave interna aleatória (uuid4) — nunca derivada do nome do
    arquivo. Mesmo prefixo de isolamento multi-tenant de
    anexo_imagem_service.gerar_storage_key (gabinetes/{id}/demandas/{id}/),
    reaproveitado aqui só por consistência — arquivos deste serviço nunca
    se misturam com fotos do atendimento público porque a storage_key é
    sempre única (uuid4)."""
    return f"gabinetes/{gabinete_id}/demandas/{demanda_id}/{uuid.uuid4().hex}.{extensao}"
