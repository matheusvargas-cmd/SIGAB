import logging
import secrets
from datetime import timedelta

from sqlalchemy import inspect, select, text
from sqlalchemy.orm import Session

from app.core.database import engine
from app.core.tempo import hoje_operacional

logger = logging.getLogger(__name__)

# Mesmo alfabeto de GabineteService (não importado — este método é o único
# caminho de criação de Gabinete que roda fora de uma Session/request
# normal, no boot do processo; mantém-se autossuficiente de propósito,
# igual ao resto desta classe).
_ALFABETO_TOKEN_PUBLICO = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
_TAMANHO_TOKEN_PUBLICO = 6


class MigrationService:
    @staticmethod
    def atualizar_schema_eleitores() -> None:
        inspector = inspect(engine)
        if "eleitores" not in inspector.get_table_names():
            return

        colunas = {coluna["name"] for coluna in inspector.get_columns("eleitores")}
        novas_colunas = {
            "whatsapp": "VARCHAR(30)",
            "nascimento": "DATE",
            "endereco": "VARCHAR(255)",
            "observacoes": "TEXT",
            "apelido": "VARCHAR(100)",
            "email": "VARCHAR(150)",
            "cpf": "VARCHAR(14)",
            "titulo_eleitor": "VARCHAR(12)",
            "zona_eleitoral": "VARCHAR(10)",
            "ref_historico": "VARCHAR(50)",
        }

        with engine.begin() as conexao:
            for nome, tipo in novas_colunas.items():
                if nome not in colunas:
                    conexao.execute(text(f"ALTER TABLE eleitores ADD COLUMN {nome} {tipo}"))
                    logger.info("Coluna %s adicionada à tabela eleitores.", nome)

    @staticmethod
    def atualizar_schema_demandas() -> None:
        inspector = inspect(engine)
        if "demandas" not in inspector.get_table_names():
            return

        colunas = {coluna["name"] for coluna in inspector.get_columns("demandas")}
        novas_colunas = {
            "categoria": "VARCHAR(60)",
            "responsavel": "VARCHAR(150)",
            "prazo": "DATE",
            "observacoes_internas": "TEXT",
            "categoria_id": "INTEGER",
            "subcategoria_id": "INTEGER",
            "ref_historico": "VARCHAR(50)",
        }

        with engine.begin() as conexao:
            for nome, tipo in novas_colunas.items():
                if nome not in colunas:
                    conexao.execute(text(f"ALTER TABLE demandas ADD COLUMN {nome} {tipo}"))
                    logger.info("Coluna %s adicionada à tabela demandas.", nome)

    @staticmethod
    def atualizar_schema_agenda() -> None:
        inspector = inspect(engine)
        if "agenda" not in inspector.get_table_names():
            return

        colunas = {coluna["name"] for coluna in inspector.get_columns("agenda")}
        novas_colunas = {
            "eleitor_id": "INTEGER",
            "responsavel": "VARCHAR(150)",
            "telefone_contato": "VARCHAR(30)",
            "status": "VARCHAR(30) DEFAULT 'Agendado'",
            "demanda_id": "INTEGER",
            "ref_historico": "VARCHAR(64)",
        }

        with engine.begin() as conexao:
            for nome, tipo in novas_colunas.items():
                if nome not in colunas:
                    conexao.execute(text(f"ALTER TABLE agenda ADD COLUMN {nome} {tipo}"))
                    logger.info("Coluna %s adicionada à tabela agenda.", nome)

    @staticmethod
    def adicionar_data_solicitacao_demandas() -> None:
        """Ponte de compatibilidade só para SQLite local, mesmo padrão de
        `adicionar_gabinete_id()`: `Base.metadata.create_all()` não adiciona
        coluna nova a uma tabela "demandas" que já existia antes desta
        etapa. Faz o mesmo backfill da migration Alembic equivalente
        (bc9c961bdf45) — a partir de data_abertura, nunca apagando/alterando
        outra coisa. Idempotente: só executa se a coluna ainda não existir.
        """
        inspector = inspect(engine)
        if "demandas" not in inspector.get_table_names():
            return

        colunas = {coluna["name"] for coluna in inspector.get_columns("demandas")}
        if "data_solicitacao" in colunas:
            return

        with engine.begin() as conexao:
            conexao.execute(text("ALTER TABLE demandas ADD COLUMN data_solicitacao DATE"))
            conexao.execute(text("UPDATE demandas SET data_solicitacao = substr(data_abertura, 1, 10)"))
            conexao.execute(
                text("UPDATE demandas SET data_solicitacao = date('now') WHERE data_solicitacao IS NULL")
            )
        logger.info("Coluna demandas.data_solicitacao adicionada e preenchida a partir de data_abertura.")

    @staticmethod
    def semear_categorias_padrao() -> None:
        """Preserva, na nova tabela de categorias configuráveis, os valores que
        o sistema já usava antes desta estrutura existir: a lista fixa
        histórica de categorias de Demanda e quaisquer valores de
        `Demanda.categoria` já gravados no banco que não estejam nessa lista.
        Idempotente: só insere nomes ainda não presentes (comparação sem
        acento/caixa).
        """
        from app.core.busca import normalizar
        from app.models.categoria import Categoria
        from app.services.demanda_service import CATEGORIAS

        inspector = inspect(engine)
        if "categorias" not in inspector.get_table_names():
            return

        with Session(engine) as sessao:
            existentes = {normalizar(categoria.nome) for categoria in sessao.query(Categoria).all()}

            nomes_a_preservar = list(CATEGORIAS)
            if "demandas" in inspector.get_table_names():
                colunas_demandas = {coluna["name"] for coluna in inspector.get_columns("demandas")}
                if "categoria" in colunas_demandas:
                    resultado = sessao.execute(
                        text("SELECT DISTINCT categoria FROM demandas WHERE categoria IS NOT NULL AND categoria != ''")
                    )
                    for (valor,) in resultado:
                        if valor and valor not in nomes_a_preservar:
                            nomes_a_preservar.append(valor)

            for nome in nomes_a_preservar:
                chave = normalizar(nome)
                if chave not in existentes:
                    sessao.add(Categoria(nome=nome, ativo=True))
                    existentes.add(chave)
                    logger.info("Categoria '%s' semeada a partir dos dados existentes.", nome)

            sessao.commit()

    @staticmethod
    def vincular_categoria_id_demandas() -> None:
        """Liga demandas antigas (que só têm o texto `categoria`) à nova
        tabela de categorias, preenchendo `categoria_id` por nome
        (ignorando acento/caixa). Não altera nem apaga o texto original em
        `categoria` — puramente aditivo, e só toca linhas com
        `categoria_id` ainda nulo, então é seguro rodar repetidamente.
        Depende de `semear_categorias_padrao()` já ter rodado, já que ela
        garante uma Categoria para todo valor histórico de `categoria`.
        """
        from app.core.busca import normalizar
        from app.models.categoria import Categoria
        from app.models.demanda import Demanda

        inspector = inspect(engine)
        if "demandas" not in inspector.get_table_names() or "categorias" not in inspector.get_table_names():
            return

        colunas_demandas = {coluna["name"] for coluna in inspector.get_columns("demandas")}
        if "categoria_id" not in colunas_demandas:
            return

        with Session(engine) as sessao:
            mapa_categorias = {
                normalizar(categoria.nome): categoria.id for categoria in sessao.query(Categoria).all()
            }

            pendentes = (
                sessao.query(Demanda)
                .filter(Demanda.categoria_id.is_(None))
                .filter(Demanda.categoria.isnot(None))
                .all()
            )
            for demanda in pendentes:
                categoria_id = mapa_categorias.get(normalizar(demanda.categoria))
                if categoria_id is not None:
                    demanda.categoria_id = categoria_id

            if pendentes:
                sessao.commit()
                logger.info("%s demanda(s) vinculada(s) à nova tabela de categorias.", len(pendentes))

    @staticmethod
    def semear_categorias_atendimento_historico() -> None:
        """Cria as categorias/subcategorias necessárias para representar os
        atendimentos históricos do atendimento.csv, conforme o mapeamento
        completo aprovado nas Etapas 10/12 (categorias sem correspondência
        direta nas fixas + as subcategorias de todo o mapeamento de
        categoria/subcategoria usado pela importação de Demandas).
        Idempotente: reaproveita categoria/subcategoria já existente com o
        mesmo nome (comparação sem acento/caixa) em vez de duplicar, e nunca
        altera uma categoria/subcategoria já existente.
        """
        from app.core.busca import normalizar
        from app.models.categoria import Categoria
        from app.models.subcategoria import Subcategoria

        inspector = inspect(engine)
        if "categorias" not in inspector.get_table_names() or "subcategorias" not in inspector.get_table_names():
            return

        novas_categorias = ["Saneamento", "Transportes", "Cultura"]
        novas_subcategorias = [
            ("Assistência Social", "Cadeira de Rodas"),
            ("Obras", "Caminhão de terra"),
            ("Saúde", "Autismo"),
            ("Obras", "Manutenção de praças e brinquedos"),
            ("Outros", "Outros"),
            ("Saúde", "Atendimento médico em UBS (clínico geral)"),
            ("Saúde", "Exames de sangue"),
            ("Saúde", "Atendimento médico com especialista"),
            ("Obras", "Asfalto"),
            ("Obras", "Poda de Árvore"),
            ("Assistência Social", "Cesta Básica"),
            ("Assistência Social", "Auxílio Doença"),
            ("Trânsito", "Placas, Lombadas e Sinais"),
            ("Saúde", "Medicamentos"),
            ("Educação", "Vaga em Escolas e Creches"),
            ("Saúde", "Ressonância"),
            ("Trânsito", "Mobilidade urbana (reclamação)"),
            ("Limpeza", "Cata-treco"),
            ("Saúde", "Exames de alta complexidade"),
            ("Saúde", "Vigilância Sanitária"),
            ("Saúde", "Cirurgias de alta complexidade"),
            ("Esporte", "Patrocínio Esportivo"),
            ("Educação", "Merenda"),
            ("Educação", "Instalação de Creches e Escolas"),
        ]

        with Session(engine) as sessao:
            categorias_existentes = {
                normalizar(categoria.nome): categoria for categoria in sessao.query(Categoria).all()
            }

            for nome in novas_categorias:
                if normalizar(nome) not in categorias_existentes:
                    categoria = Categoria(nome=nome, ativo=True)
                    sessao.add(categoria)
                    sessao.flush()
                    categorias_existentes[normalizar(nome)] = categoria
                    logger.info("Categoria '%s' criada (histórico de atendimento).", nome)

            for nome_categoria, nome_subcategoria in novas_subcategorias:
                categoria = categorias_existentes.get(normalizar(nome_categoria))
                if categoria is None:
                    logger.warning(
                        "Categoria '%s' não encontrada; subcategoria '%s' não pôde ser criada.",
                        nome_categoria,
                        nome_subcategoria,
                    )
                    continue

                existentes_sub = {
                    normalizar(subcategoria.nome)
                    for subcategoria in sessao.query(Subcategoria)
                    .filter(Subcategoria.categoria_id == categoria.id)
                    .all()
                }
                if normalizar(nome_subcategoria) not in existentes_sub:
                    sessao.add(
                        Subcategoria(categoria_id=categoria.id, nome=nome_subcategoria, ativo=True)
                    )
                    logger.info(
                        "Subcategoria '%s' criada em '%s' (histórico de atendimento).",
                        nome_subcategoria,
                        nome_categoria,
                    )

            sessao.commit()

    @staticmethod
    def semear_categorias_demandas_reais() -> None:
        """Cria as categorias/subcategorias necessárias para o mapeamento
        aprovado das 18 categorias do CSV real de demandas do gabinete
        (mapeamento categoria-a-categoria confirmado pelo usuário). Reaproveita
        categoria/subcategoria já existente (ex.: Transportes, Esporte /
        Patrocínio Esportivo, Trânsito / Placas, Lombadas e Sinais) — só cria
        o que realmente não existe ainda. Idempotente, mesmo padrão de
        `semear_categorias_atendimento_historico`.
        """
        from app.core.busca import normalizar
        from app.models.categoria import Categoria
        from app.models.subcategoria import Subcategoria

        inspector = inspect(engine)
        if "categorias" not in inspector.get_table_names() or "subcategorias" not in inspector.get_table_names():
            return

        novas_categorias = ["Segurança Pública"]
        novas_subcategorias = [
            ("Obras", "Manutenção de áreas públicas"),
            ("Outros", "Informações na Prefeitura"),
            ("Saúde", "Atendimento médico"),
            ("Educação", "Material Escolar"),
            ("Saúde", "Medicamentos e exames"),
        ]

        with Session(engine) as sessao:
            categorias_existentes = {
                normalizar(categoria.nome): categoria for categoria in sessao.query(Categoria).all()
            }

            for nome in novas_categorias:
                if normalizar(nome) not in categorias_existentes:
                    categoria = Categoria(nome=nome, ativo=True)
                    sessao.add(categoria)
                    sessao.flush()
                    categorias_existentes[normalizar(nome)] = categoria
                    logger.info("Categoria '%s' criada (mapeamento de demandas reais).", nome)

            for nome_categoria, nome_subcategoria in novas_subcategorias:
                categoria = categorias_existentes.get(normalizar(nome_categoria))
                if categoria is None:
                    logger.warning(
                        "Categoria '%s' não encontrada; subcategoria '%s' não pôde ser criada.",
                        nome_categoria,
                        nome_subcategoria,
                    )
                    continue

                existentes_sub = {
                    normalizar(subcategoria.nome)
                    for subcategoria in sessao.query(Subcategoria)
                    .filter(Subcategoria.categoria_id == categoria.id)
                    .all()
                }
                if normalizar(nome_subcategoria) not in existentes_sub:
                    sessao.add(
                        Subcategoria(categoria_id=categoria.id, nome=nome_subcategoria, ativo=True)
                    )
                    logger.info(
                        "Subcategoria '%s' criada em '%s' (mapeamento de demandas reais).",
                        nome_subcategoria,
                        nome_categoria,
                    )

            sessao.commit()

    @staticmethod
    def relaxar_eleitor_obrigatorio_demandas() -> None:
        """A partir desta etapa, uma Demanda pode existir sem eleitor
        vinculado — o sistema de origem (Meu Mandato) permite "Ref. eleitor"
        vazio ou não encontrado (ex.: demandas do próprio gabinete, sem
        munícipe associado). O schema original declarava `eleitor_id` como
        NOT NULL; SQLite não tem um `ALTER TABLE` que remova essa
        constraint, então quando necessário a tabela é reconstruída pelo
        procedimento padrão do próprio SQLite para isso: renomeia a tabela
        atual, recria "demandas" a partir do model atual (já com
        `eleitor_id` nullable), copia os dados linha a linha preservando
        todas as colunas, descarta a tabela renomeada. Idempotente: só
        executa se a coluna ainda estiver NOT NULL (banco novo já nasce
        nullable via `Base.metadata.create_all`, então não entra aqui).
        """
        from app.models.demanda import Demanda

        inspector = inspect(engine)
        if "demandas" not in inspector.get_table_names():
            return

        colunas = {coluna["name"]: coluna for coluna in inspector.get_columns("demandas")}
        coluna_eleitor = colunas.get("eleitor_id")
        if coluna_eleitor is None or coluna_eleitor["nullable"]:
            return

        nomes_colunas = ", ".join(colunas.keys())
        with engine.begin() as conexao:
            conexao.execute(text("ALTER TABLE demandas RENAME TO demandas_migracao_antiga"))
            Demanda.__table__.create(bind=conexao)
            conexao.execute(
                text(
                    f"INSERT INTO demandas ({nomes_colunas}) "
                    f"SELECT {nomes_colunas} FROM demandas_migracao_antiga"
                )
            )
            conexao.execute(text("DROP TABLE demandas_migracao_antiga"))
        logger.info(
            "Coluna demandas.eleitor_id relaxada para permitir NULL (demanda sem eleitor vinculado)."
        )

    @staticmethod
    def adicionar_gabinete_id() -> None:
        """Ponte de compatibilidade só para instalações SQLite locais que já
        existiam antes desta fase multi-tenant: `Base.metadata.create_all()`
        cria tabelas novas (gabinetes, membros_gabinete, usuarios) sozinho,
        mas não adiciona coluna nova a uma tabela que já existe — por isso
        cada tabela de negócio precisa desse ALTER TABLE explícito aqui.

        Esta é a fronteira exata da separação adotada nesta fase: qualquer
        evolução de schema *nova*, a partir de agora, é feita por migração
        Alembic (ver migrations/) — inclusive esta mesma coluna, já
        versionada lá para PostgreSQL. Este método só existe para o SQLite
        local que roda fora do fluxo do Alembic (ver main.py) continuar
        subindo sozinho sem exigir `alembic upgrade head` manual. Idempotente
        e sempre nullable — nunca invalida dado existente.
        """
        inspector = inspect(engine)
        tabelas_alvo = ["eleitores", "demandas", "agenda", "categorias"]

        with engine.begin() as conexao:
            for tabela in tabelas_alvo:
                if tabela not in inspector.get_table_names():
                    continue
                colunas = {coluna["name"] for coluna in inspector.get_columns(tabela)}
                if "gabinete_id" not in colunas:
                    conexao.execute(text(f"ALTER TABLE {tabela} ADD COLUMN gabinete_id INTEGER"))
                    logger.info("Coluna %s.gabinete_id adicionada (multi-tenant, nullable).", tabela)

    @staticmethod
    def adicionar_controle_assinatura() -> None:
        """Ponte de compatibilidade só para SQLite local que já existia
        antes da Fase 1 (controle de validade/assinatura) — mesmo padrão de
        `adicionar_gabinete_id()`/`adicionar_data_solicitacao_demandas()`:
        `Base.metadata.create_all()` não adiciona coluna nova a uma tabela
        "gabinetes" que já existia antes desta etapa. Faz o mesmo backfill
        da migration Alembic equivalente (082b4c3629e0): todo gabinete já
        existente recebe status_assinatura='ATIVO' e vencimento bem no
        futuro — nunca TRIAL com 7 dias, que bloquearia quem já usa a
        instalação local. Precisa rodar antes de
        `garantir_gabinete_padrao_local()` (que lê/cria linhas de Gabinete
        já esperando essas colunas existirem). Idempotente: só executa se
        a coluna ainda não existir.
        """
        inspector = inspect(engine)
        if "gabinetes" not in inspector.get_table_names():
            return

        colunas = {coluna["name"] for coluna in inspector.get_columns("gabinetes")}
        if "status_assinatura" in colunas:
            return

        with engine.begin() as conexao:
            conexao.execute(text("ALTER TABLE gabinetes ADD COLUMN status_assinatura VARCHAR(20)"))
            conexao.execute(text("ALTER TABLE gabinetes ADD COLUMN plano VARCHAR(20)"))
            conexao.execute(text("ALTER TABLE gabinetes ADD COLUMN assinatura_inicio DATE"))
            conexao.execute(text("ALTER TABLE gabinetes ADD COLUMN assinatura_vencimento DATE"))
            conexao.execute(text("UPDATE gabinetes SET assinatura_inicio = substr(criado_em, 1, 10)"))
            conexao.execute(
                text("UPDATE gabinetes SET assinatura_inicio = :hoje WHERE assinatura_inicio IS NULL"),
                {"hoje": hoje_operacional().isoformat()},
            )
            conexao.execute(
                text("UPDATE gabinetes SET status_assinatura = 'ATIVO' WHERE status_assinatura IS NULL")
            )
            conexao.execute(
                text(
                    "UPDATE gabinetes SET assinatura_vencimento = date(assinatura_inicio, '+10 years') "
                    "WHERE assinatura_vencimento IS NULL"
                )
            )
        logger.info(
            "Colunas de assinatura adicionadas a gabinetes (SQLite local) — gabinetes existentes marcados ATIVO."
        )

    @staticmethod
    def adicionar_personalizacao_dashboard() -> None:
        """Ponte de compatibilidade só para SQLite local — mesmo padrão de
        adicionar_integracao_asaas() logo abaixo. Todas as colunas
        nascem nulas (nenhum gabinete já tem preferência salva; o
        dashboard cai nos padrões — ver GabineteService.
        obter_cards_dashboard). Idempotente: só executa o que ainda não
        existir."""
        inspector = inspect(engine)
        if "gabinetes" not in inspector.get_table_names():
            return
        colunas = {coluna["name"] for coluna in inspector.get_columns("gabinetes")}
        if "dashboard_cards_ativos" not in colunas:
            with engine.begin() as conexao:
                conexao.execute(text("ALTER TABLE gabinetes ADD COLUMN dashboard_cards_ativos TEXT"))
                conexao.execute(text("ALTER TABLE gabinetes ADD COLUMN nota_dashboard TEXT"))
                conexao.execute(
                    text("ALTER TABLE gabinetes ADD COLUMN nota_dashboard_atualizada_em DATETIME")
                )
                conexao.execute(
                    text("ALTER TABLE gabinetes ADD COLUMN nota_dashboard_atualizado_por_id INTEGER")
                )
            logger.info("Colunas de personalização do dashboard adicionadas a gabinetes (SQLite local).")

    @staticmethod
    def adicionar_google_calendar() -> None:
        """Ponte de compatibilidade só para SQLite local — mesmo padrão de
        adicionar_personalizacao_dashboard() acima. Todas as colunas
        nascem nulas (nenhum gabinete/compromisso já tem integração
        configurada). Idempotente: só executa o que ainda não existir."""
        inspector = inspect(engine)
        if "gabinetes" in inspector.get_table_names():
            colunas_gabinetes = {coluna["name"] for coluna in inspector.get_columns("gabinetes")}
            if "google_calendar_refresh_token" not in colunas_gabinetes:
                with engine.begin() as conexao:
                    conexao.execute(
                        text("ALTER TABLE gabinetes ADD COLUMN google_calendar_refresh_token TEXT")
                    )
                    conexao.execute(
                        text("ALTER TABLE gabinetes ADD COLUMN google_calendar_email VARCHAR(150)")
                    )
                    conexao.execute(
                        text("ALTER TABLE gabinetes ADD COLUMN google_calendar_conectado_em DATETIME")
                    )
                    conexao.execute(
                        text(
                            "ALTER TABLE gabinetes ADD COLUMN google_calendar_conectado_por_id INTEGER"
                        )
                    )
                logger.info("Colunas de integração Google Agenda adicionadas a gabinetes (SQLite local).")

        if "agenda" in inspector.get_table_names():
            colunas_agenda = {coluna["name"] for coluna in inspector.get_columns("agenda")}
            if "google_calendar_event_id" not in colunas_agenda:
                with engine.begin() as conexao:
                    conexao.execute(
                        text("ALTER TABLE agenda ADD COLUMN google_calendar_event_id VARCHAR(255)")
                    )
                    conexao.execute(
                        text("ALTER TABLE agenda ADD COLUMN google_calendar_link VARCHAR(512)")
                    )
                logger.info("Colunas de integração Google Agenda adicionadas a agenda (SQLite local).")

    @staticmethod
    def adicionar_mensagens_whatsapp_personalizadas() -> None:
        """Ponte de compatibilidade só para SQLite local — mesmo padrão de
        adicionar_personalizacao_dashboard() acima. Nulo = gabinete nunca
        personalizou, usa o texto padrão (ver WhatsappLinkService.
        MENSAGEM_*_PADRAO). Idempotente: só executa o que ainda não existir."""
        inspector = inspect(engine)
        if "gabinetes" not in inspector.get_table_names():
            return
        colunas = {coluna["name"] for coluna in inspector.get_columns("gabinetes")}
        if "mensagem_whatsapp_aniversario" not in colunas:
            with engine.begin() as conexao:
                conexao.execute(
                    text("ALTER TABLE gabinetes ADD COLUMN mensagem_whatsapp_aniversario TEXT")
                )
                conexao.execute(
                    text("ALTER TABLE gabinetes ADD COLUMN mensagem_whatsapp_demanda TEXT")
                )
            logger.info("Colunas de mensagens do WhatsApp personalizadas adicionadas a gabinetes (SQLite local).")

    @staticmethod
    def adicionar_tamanho_cards_dashboard() -> None:
        """Ponte de compatibilidade só para SQLite local — mesmo padrão de
        adicionar_personalizacao_dashboard() acima. Nulo = gabinete nunca
        escolheu, todos os cards ajustáveis caem no tamanho padrão (ver
        GabineteService.obter_tamanhos_cards_dashboard). Idempotente: só
        executa o que ainda não existir."""
        inspector = inspect(engine)
        if "gabinetes" not in inspector.get_table_names():
            return
        colunas = {coluna["name"] for coluna in inspector.get_columns("gabinetes")}
        if "dashboard_cards_tamanho" not in colunas:
            with engine.begin() as conexao:
                conexao.execute(text("ALTER TABLE gabinetes ADD COLUMN dashboard_cards_tamanho TEXT"))
            logger.info("Coluna de tamanho dos cards do dashboard adicionada a gabinetes (SQLite local).")

    @staticmethod
    def adicionar_integracao_asaas() -> None:
        """Ponte de compatibilidade só para SQLite local que já existia
        antes da Fase 2 (integração de pagamentos com o Asaas) — mesmo
        padrão de `adicionar_controle_assinatura()`. Diferente daquela,
        aqui não há nenhum backfill: os três identificadores são
        opcionais desde o início (nenhum gabinete existente tem
        cliente/checkout no Asaas ainda), e as tabelas de eventos de
        webhook (entrega) e de pagamentos processados (idempotência
        financeira, correção pós-auditoria) começam vazias. Idempotente:
        só executa o que ainda não existir."""
        inspector = inspect(engine)
        if "gabinetes" in inspector.get_table_names():
            colunas = {coluna["name"] for coluna in inspector.get_columns("gabinetes")}
            if "asaas_customer_id" not in colunas:
                with engine.begin() as conexao:
                    conexao.execute(text("ALTER TABLE gabinetes ADD COLUMN asaas_customer_id VARCHAR(64)"))
                    conexao.execute(
                        text("ALTER TABLE gabinetes ADD COLUMN asaas_subscription_id VARCHAR(64)")
                    )
                    conexao.execute(text("ALTER TABLE gabinetes ADD COLUMN asaas_checkout_id VARCHAR(64)"))
                logger.info("Colunas de integração Asaas adicionadas a gabinetes (SQLite local).")

        if "asaas_webhook_events" not in inspector.get_table_names():
            with engine.begin() as conexao:
                conexao.execute(
                    text(
                        "CREATE TABLE asaas_webhook_events ("
                        "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                        "event_id VARCHAR(100) NOT NULL UNIQUE, "
                        "event_type VARCHAR(60) NOT NULL, "
                        "received_at DATETIME NOT NULL, "
                        "processed_at DATETIME, "
                        "status VARCHAR(20) NOT NULL, "
                        "payload TEXT"
                        ")"
                    )
                )
            logger.info("Tabela asaas_webhook_events criada (SQLite local).")

        if "asaas_pagamentos_processados" not in inspector.get_table_names():
            # Idempotência FINANCEIRA (correção pós-auditoria) — distinta
            # da idempotência de entrega acima (event_id). UNIQUE em
            # asaas_identificador_cobranca (sempre um payment.id — nunca
            # checkout.id, ver app/services/assinatura_service.py)
            # garante que a mesma cobrança real nunca renova mais de uma
            # vez, mesmo descrita por eventos diferentes
            # (PAYMENT_CONFIRMED e depois PAYMENT_RECEIVED).
            with engine.begin() as conexao:
                conexao.execute(
                    text(
                        "CREATE TABLE asaas_pagamentos_processados ("
                        "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                        "asaas_identificador_cobranca VARCHAR(64) NOT NULL UNIQUE, "
                        "gabinete_id INTEGER NOT NULL REFERENCES gabinetes(id), "
                        "asaas_subscription_id VARCHAR(64), "
                        "event_id VARCHAR(100) NOT NULL, "
                        "plano VARCHAR(20) NOT NULL, "
                        "processado_em DATETIME NOT NULL"
                        ")"
                    )
                )
            logger.info("Tabela asaas_pagamentos_processados criada (SQLite local).")

    @staticmethod
    def garantir_gabinete_padrao_local() -> None:
        """Só para SQLite local (instalação single-tenant já existente antes
        da Fase 1): garante um Gabinete padrão e vincula a ele qualquer dado
        com gabinete_id ainda nulo — tanto dado legado (importado antes desta
        fase) quanto categoria global criada pelos métodos de seed acima
        (que não atribuem gabinete_id, por serem anteriores ao conceito de
        gabinete). Sem isso, todo esse dado ficaria invisível depois que os
        serviços passaram a filtrar estritamente por gabinete_id.

        Idempotente: só cria o gabinete se nenhum existir, e só atualiza
        linhas com gabinete_id NULL — nunca toca dado já vinculado a outro
        gabinete. Não roda em PostgreSQL: lá o primeiro gabinete/admin é
        criado pelo script de bootstrap (scripts/criar_primeiro_admin.py),
        nunca automaticamente no boot.
        """
        from app.models.gabinete import Gabinete

        inspector = inspect(engine)
        if "gabinetes" not in inspector.get_table_names():
            return

        with Session(engine) as sessao:
            gabinete = sessao.query(Gabinete).order_by(Gabinete.id).first()
            if gabinete is None:
                token = None
                for _ in range(10):
                    candidato = "".join(
                        secrets.choice(_ALFABETO_TOKEN_PUBLICO)
                        for _ in range(_TAMANHO_TOKEN_PUBLICO)
                    )
                    if sessao.scalar(select(Gabinete).where(Gabinete.public_token == candidato)) is None:
                        token = candidato
                        break
                hoje = hoje_operacional()
                gabinete = Gabinete(
                    nome="Gabinete Principal",
                    ativo=True,
                    public_token=token,
                    # Instalação desktop/standalone (SQLite local) — não é
                    # um cadastro comercial novo, então nunca entra em
                    # TRIAL de 7 dias: mesmo default seguro usado pela
                    # migration para gabinetes já existentes (ATIVO, bem
                    # no futuro), para nunca bloquear quem já usa o
                    # sistema localmente.
                    status_assinatura="ATIVO",
                    plano=None,
                    assinatura_inicio=hoje,
                    assinatura_vencimento=hoje + timedelta(days=3650),
                )
                sessao.add(gabinete)
                sessao.flush()
                logger.info("Gabinete padrão '%s' criado para a instalação local.", gabinete.nome)

            tabelas_alvo = ["eleitores", "demandas", "agenda", "categorias"]
            for tabela in tabelas_alvo:
                if tabela not in inspector.get_table_names():
                    continue
                colunas = {coluna["name"] for coluna in inspector.get_columns(tabela)}
                if "gabinete_id" not in colunas:
                    continue
                resultado = sessao.execute(
                    text(f"UPDATE {tabela} SET gabinete_id = :gid WHERE gabinete_id IS NULL"),
                    {"gid": gabinete.id},
                )
                if resultado.rowcount:
                    logger.info(
                        "%s linha(s) de %s vinculada(s) ao gabinete padrão.",
                        resultado.rowcount,
                        tabela,
                    )

            sessao.commit()

    @staticmethod
    def semear_categorias_para_gabinete(gabinete_id: int) -> None:
        """Cria, para um gabinete específico, a lista fixa histórica de
        categorias de Demanda (mesmo conjunto usado por
        `semear_categorias_padrao` para instalações locais) — usado pelo
        script de bootstrap ao criar um gabinete novo em PostgreSQL, já que
        lá não existe seed automático no boot. Idempotente: só cria o nome
        que ainda não existir nesse gabinete (comparação sem acento/caixa).
        """
        from app.core.busca import normalizar
        from app.models.categoria import Categoria
        from app.services.demanda_service import CATEGORIAS

        inspector = inspect(engine)
        if "categorias" not in inspector.get_table_names():
            return

        with Session(engine) as sessao:
            existentes = {
                normalizar(categoria.nome)
                for categoria in sessao.query(Categoria)
                .filter(Categoria.gabinete_id == gabinete_id)
                .all()
            }
            for nome in CATEGORIAS:
                if normalizar(nome) not in existentes:
                    sessao.add(Categoria(gabinete_id=gabinete_id, nome=nome, ativo=True))
                    existentes.add(normalizar(nome))
            sessao.commit()
