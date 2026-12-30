from __future__ import annotations

import unicodedata
from decimal import Decimal

from django.conf import settings
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models, transaction
from django.db.models import Max
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.utils import timezone


class Parceiro(models.Model):
    codigo_pdv = models.CharField("Código PDV", max_length=32, unique=True)
    nome = models.CharField("Nome", max_length=120)
    razao_social = models.CharField(
        "Razão social",
        max_length=200,
        blank=True,
        help_text=(
            "Igual à coluna Razão Social do Sysmap/Supply (gestão de terceiros) "
            "e do comissionamento (PEDIDO / LINHA_A_LINHA)."
        ),
    )
    contato_nome = models.CharField(
        "Contato principal (legado)",
        max_length=120,
        blank=True,
        help_text="Preferir cadastro em Contatos do PDV.",
    )
    email = models.EmailField(blank=True)
    telefone = models.CharField(max_length=40, blank=True)
    ativo = models.BooleanField(default=True)
    especialista = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="parceiros_especialista",
        verbose_name="Especialista",
        help_text="Responsável NIO por este PDV. Vê e trata as demandas deste parceiro.",
    )
    usuario = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="parceiro_conta",
        verbose_name="Conta de login",
        help_text="Usuário Django deste PDV. O login é o código do PDV.",
    )
    token_acesso = models.CharField(
        max_length=64,
        blank=True,
        help_text="Legado. Na migração vira senha hasheada; não use mais no portal.",
    )
    data_credenciamento = models.DateField(
        "Data credenciamento",
        null=True,
        blank=True,
        help_text="Usada no ranking VB (Regular >6 meses · Iniciante ≤6 meses).",
    )
    endereco = models.TextField("Endereço", blank=True)
    emails_empresario = models.TextField(
        "E-mail(s) do empresário",
        blank=True,
        help_text="Um ou mais e-mails, separados por vírgula ou quebra de linha.",
    )
    bko_ativo = models.BooleanField(
        "Participa do Projeto BKO",
        default=False,
        db_index=True,
        help_text=(
            "Lista oficial de participantes do Projeto BKO. "
            "Qualificação para entrar/sair é derivada da faixa da competência."
        ),
    )
    criado_em = models.DateTimeField(auto_now_add=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["nome"]
        verbose_name = "Parceiro"
        verbose_name_plural = "Parceiros"

    def __str__(self) -> str:
        return f"{self.codigo_pdv} - {self.nome}"


class ContatoParceiro(models.Model):
    """Pessoa autorizada a abrir demandas em nome do PDV."""

    class Cargo(models.TextChoices):
        EMPRESARIO = "Empresário", "Empresário"
        BACKOFFICE = "Backoffice", "Backoffice"

    parceiro = models.ForeignKey(
        Parceiro, on_delete=models.CASCADE, related_name="contatos"
    )
    nome = models.CharField(max_length=120)
    email = models.EmailField(blank=True)
    telefone = models.CharField("WhatsApp / telefone", max_length=40, blank=True)
    cargo = models.CharField(
        max_length=80,
        blank=True,
        choices=Cargo.choices,
    )
    token_acesso = models.CharField(
        max_length=64,
        blank=True,
        help_text="Legado — o portal usa apenas o token do PDV.",
    )
    ativo = models.BooleanField(default=True)
    criado_em = models.DateTimeField(auto_now_add=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["nome"]
        verbose_name = "Contato do parceiro"
        verbose_name_plural = "Contatos do parceiro"
        constraints = [
            models.UniqueConstraint(
                fields=["parceiro", "nome"],
                name="uniq_contato_nome_por_parceiro",
            )
        ]

    def __str__(self) -> str:
        return f"{self.nome} ({self.parceiro.codigo_pdv})"

    def eh_empresario(self) -> bool:
        texto = unicodedata.normalize("NFKD", self.cargo or "")
        texto = "".join(c for c in texto if not unicodedata.combining(c)).casefold().strip()
        return texto in {
            "empresario",
            "empresaria",
            "diretor",
            "diretora",
            "socio",
            "socia",
            "proprietario",
            "proprietaria",
            "dono",
            "dona",
        }


class TipoDemanda(models.TextChoices):
    AGENDAR_REAGENDAR = "agendar_reagendar", "Orientações de pendências"
    ENDERECO_DOC = "endereco_doc", "Endereço do Pedido"
    STATUS_PEDIDO = "status_pedido", "Status do pedido - agendamento atual"
    PRIORIDADE_ELITE = "prioridade_elite", "Prioridade na instalação (Grupo Elite)"
    RESET_SENHA = "reset_senha", "Reset de senha"
    REMOVER_AUTHENTICATOR = (
        "remover_authenticator",
        "Remover Dispositivo do Authenticator",
    )
    VIABILIDADE = "viabilidade", "Consulta de viabilidade (sistema fora)"
    ACESSO_APP = "acesso_app", "Chamado acesso App NIO"
    ABRIR_CHAMADO_TI = "abrir_chamado_ti", "Abrir chamado com TI"
    MOBILIDADE_5G_CHIP = (
        "mobilidade_5g_chip",
        "Problema Mobilidade 5G",
    )
    SEM_SLOT = "sem_slot", "Sinalização — sem slot / liberação de agenda"
    INSTALACAO_FISICA = "instalacao_fisica", "Sinalização — instalação física / pendência"
    REPARO = "reparo", "Reparo — internet pós-instalação (até 14 dias)"
    PENDENCIA_INDEVIDA = "pendencia_indevida", "Pendência indevida"
    PENDENCIA_TECNICA = "pendencia_tecnica", "Pendência técnica"
    AGENDA_NAO_CUMPRIDA = "agenda_nao_cumprida", "Agenda não cumprida"
    SLOT_ALONGADO = "slot_alongado", "Slot alongado"
    REAGENDAMENTO_NAO_SOLICITADO = "reagendamento_nao_solicitado", "Reagendamento não solicitado"
    AGENDAMENTO_CANCELADO = "agendamento_cancelado", "Agendamento cancelado"
    CANCELAMENTO_REEMISSAO = "cancelamento_reemissao_indevida", "Cancelamento/reemissão indevida"
    OS_NAO_ATRIBUIDA = "os_nao_atribuida", "OS não atribuída"
    VAZAMENTO_DADOS = "vazamento_dados", "Vazamento de dados"
    GESTAO_ACESSOS = "gestao_acessos", "Apoio gestão de acessos"
    ABRIR_GA_BRPRONTO = "abrir_ga_brpronto", "Abrir GA para BrPronto"
    OUTROS = "outros", "Outros / suporte geral"


def tipos_demanda_ordenados() -> list[tuple[str, str]]:
    """Retorna as opções de TipoDemanda em ordem alfabética pelo rótulo (ignorando acentos/caixa)."""

    def _chave(par: tuple[str, str]) -> str:
        norm = unicodedata.normalize("NFKD", str(par[1] or ""))
        return "".join(c for c in norm if not unicodedata.combining(c)).casefold().strip()

    return sorted(TipoDemanda.choices, key=_chave)



class VariacaoSemSlot(models.TextChoices):
    SEM_AGENDA = "sem_agenda", "Pedido sem slot para agendar"
    AGENDADO_D1 = "agendado_d1", "Já agendado — sem slot D+1"


class Recorrencia(models.TextChoices):
    NAO = "nao", "Não"
    SIM = "sim", "Sim"


class StatusTicket(models.TextChoices):
    NOVO = "novo", "Novo"
    RETORNO_PARCEIRO = "retorno_parceiro", "Retorno do parceiro"
    EM_ANALISE = "em_analise", "Em análise"
    AGUARDANDO_PARCEIRO = "aguardando_parceiro", "Aguardando parceiro"
    ENCAMINHADO = "encaminhado", "Encaminhado"
    RESOLVIDO = "resolvido", "Resolvido"
    FECHADO = "fechado", "Fechado"
    CANCELADO = "cancelado", "Cancelado"


STATUS_A_TRATAR = (StatusTicket.NOVO, StatusTicket.RETORNO_PARCEIRO)


class Prioridade(models.TextChoices):
    BAIXA = "baixa", "Baixa"
    NORMAL = "normal", "Normal"
    ALTA = "alta", "Alta"
    URGENTE = "urgente", "Urgente"


class Turno(models.TextChoices):
    MANHA = "manha", "Manhã"
    TARDE = "tarde", "Tarde"
    INTEGRAL = "integral", "Integral / indiferente"


class Ticket(models.Model):
    protocolo = models.CharField(max_length=20, unique=True, editable=False)
    parceiro = models.ForeignKey(
        Parceiro, on_delete=models.PROTECT, related_name="tickets"
    )
    contato = models.ForeignKey(
        "ContatoParceiro",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="tickets",
        verbose_name="Contato que abriu",
    )
    tipo = models.CharField(max_length=40, choices=TipoDemanda.choices)
    status = models.CharField(
        max_length=30, choices=StatusTicket.choices, default=StatusTicket.NOVO, db_index=True
    )
    prioridade = models.CharField(
        max_length=20, choices=Prioridade.choices, default=Prioridade.NORMAL
    )

    # Campos comuns / melhorias vs Forms
    solicitante_nome = models.CharField("Quem solicita", max_length=120, blank=True)
    solicitante_contato = models.CharField("Telefone/WhatsApp", max_length=60, blank=True)
    pedido = models.CharField("Pedido / OS", max_length=80, blank=True)
    pedidos_extras = models.TextField(
        "Pedidos adicionais",
        blank=True,
        help_text="Um por linha — melhoria vs Forms (só 1 pedido).",
    )
    documento_cliente = models.CharField("CPF/CNPJ", max_length=20, blank=True)
    tt = models.CharField("TT", max_length=80, blank=True)
    tt_vendedor = models.CharField("TT do vendedor", max_length=80, blank=True)
    tt_backoffice = models.CharField(
        "TT do backoffice de cadastro",
        max_length=80,
        blank=True,
        help_text="TT do backoffice de cadastro do pedido com problema.",
    )
    cep = models.CharField("CEP", max_length=12, blank=True)
    logradouro = models.CharField("Logradouro", max_length=180, blank=True)
    numero_fachada = models.CharField("Nº fachada", max_length=40, blank=True)
    complemento = models.CharField("Complemento", max_length=80, blank=True)
    bairro = models.CharField("Bairro", max_length=120, blank=True)
    cidade = models.CharField("Cidade", max_length=120, blank=True)
    uf = models.CharField("UF", max_length=2, blank=True)
    endereco_completo = models.CharField(
        "Endereço completo",
        max_length=255,
        blank=True,
        help_text="Montado automaticamente pelo ViaCEP + nº/complemento.",
    )
    data_desejada = models.DateField("Data desejada", null=True, blank=True)
    turno = models.CharField(max_length=20, choices=Turno.choices, blank=True)
    nome_cliente = models.CharField("Nome do cliente", max_length=180, blank=True)
    data_instalacao = models.DateField("Data da instalação", null=True, blank=True)
    data_alternativa = models.DateField(
        "Opção 2 — Data",
        null=True,
        blank=True,
        help_text="Segunda opção de data para retorno do técnico (reparo).",
    )
    turno_alternativo = models.CharField(
        "Opção 2 — Turno",
        max_length=20,
        choices=Turno.choices,
        blank=True,
    )
    sa = models.CharField("SA", max_length=80, blank=True)
    tipo_pendencia = models.CharField("Tipo da pendência", max_length=80, blank=True)
    recorrencia = models.CharField(
        "Recorrência",
        max_length=10,
        choices=Recorrencia.choices,
        blank=True,
    )
    variacao_sem_slot = models.CharField(
        "Situação do pedido",
        max_length=20,
        choices=VariacaoSemSlot.choices,
        blank=True,
    )
    cargo_acesso = models.CharField("Cargo", max_length=80, blank=True)
    rg = models.CharField("RG", max_length=30, blank=True)
    email_solicitante = models.EmailField("E-mail", blank=True)
    descricao = models.TextField("Descrição detalhada", blank=True)
    descricao_limpa = models.TextField(
        "Descrição revisada (IA)",
        null=True,
        blank=True,
        help_text="Versão revisada por IA para leitura; a descrição original permanece intacta.",
    )
    observacoes = models.TextField(blank=True)
    problema_ti = models.ForeignKey(
        "ProblemaChamadoTI",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="tickets",
        verbose_name="Tipo de problema",
    )
    problema_mobilidade = models.ForeignKey(
        "ProblemaMobilidade",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="tickets",
        verbose_name="Problema de mobilidade",
    )
    protocolo_atendimento = models.CharField(
        "Protocolo de atendimento",
        max_length=80,
        blank=True,
        help_text="Protocolo aberto no 0800 001 1000 ou no WhatsApp 21 3605-1000.",
    )
    orientado_config_rede = models.CharField(
        "Cliente orientado sobre configurações de rede",
        max_length=3,
        choices=Recorrencia.choices,
        blank=True,
    )
    orientado_config_apn = models.CharField(
        "Cliente orientado sobre configurações de APN",
        max_length=3,
        choices=Recorrencia.choices,
        blank=True,
    )

    # Tratamento (espelha planilha: STATUS / RETORNO / DETALHES)
    resultado_status = models.CharField(
        "STATUS",
        max_length=255,
        blank=True,
        help_text="Resumo operacional (ex.: SOLICITADA PRIORIDADE, AGENDAMENTO CANCELADO...).",
        db_index=True,
    )
    retorno_dados = models.JSONField(
        "Dados do retorno",
        default=dict,
        blank=True,
        help_text="Campos estruturados da resposta (senha, endereço consultado, etc.).",
    )
    resposta_publica = models.TextField(
        "RETORNO",
        blank=True,
        help_text="Texto de retorno ao parceiro / registro do que foi feito.",
    )
    nota_interna = models.TextField(
        "DETALHES",
        blank=True,
        help_text="Detalhes internos de acompanhamento (não necessariamente público).",
    )
    destino_encaminhamento = models.CharField(max_length=120, blank=True)
    atendente = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="tickets_atendidos",
    )

    criado_em = models.DateTimeField(auto_now_add=True, db_index=True)
    atualizado_em = models.DateTimeField(auto_now=True)
    primeiro_atendimento_em = models.DateTimeField(null=True, blank=True)
    resolvido_em = models.DateTimeField(null=True, blank=True)
    resposta_iniciada_em = models.DateTimeField(
        "Início do tratamento",
        null=True,
        blank=True,
        help_text="Momento em que o atendente clicou em Responder.",
    )
    resposta_salva_em = models.DateTimeField(
        "Fim do tratamento",
        null=True,
        blank=True,
        help_text="Momento em que a resposta foi salva.",
    )
    tempo_retorno_segundos = models.PositiveIntegerField(
        "Retorno de tratamento (s)",
        null=True,
        blank=True,
        help_text="Tempo entre clicar em Responder e Salvar resposta (primeira vez).",
    )
    alerta_sla_enviado = models.BooleanField(
        "Alerta de SLA enviado",
        default=False,
        db_index=True,
        help_text="Evita reenvio do alerta de violação de SLA para a gerência.",
    )
    avaliacao_retorno = models.PositiveSmallIntegerField(
        "Nota do retorno (CSAT)",
        null=True,
        blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(5)],
        help_text="Avaliação do parceiro sobre o retorno (1 a 5 estrelas).",
    )
    avaliacao_retorno_em = models.DateTimeField(
        "Avaliado em",
        null=True,
        blank=True,
    )
    reincidente = models.BooleanField(
        "Reincidente",
        default=False,
        db_index=True,
        help_text="Marcado quando o parceiro reabre o mesmo protocolo após resolução.",
    )
    reaberto_em = models.DateTimeField(
        "Reaberto em",
        null=True,
        blank=True,
    )
    retorno_parceiro_em = models.DateTimeField(
        "Retorno do parceiro em",
        null=True,
        blank=True,
        help_text="Momento em que a mensagem do parceiro devolveu a demanda para A tratar.",
    )

    class Meta:
        ordering = ["-criado_em"]
        indexes = [
            models.Index(fields=["status", "-criado_em"]),
            models.Index(fields=["tipo", "status"]),
        ]

    def __str__(self) -> str:
        return f"{self.protocolo} · {self.get_tipo_display()}"

    @staticmethod
    def gerar_protocolo() -> str:
        ano = timezone.localtime().year
        prefix = f"{ano}-"
        with transaction.atomic():
            ultimo = (
                Ticket.objects.select_for_update()
                .filter(protocolo__startswith=prefix)
                .aggregate(Max("protocolo"))
                .get("protocolo__max")
            )
            seq = 1
            if ultimo:
                try:
                    seq = int(ultimo.split("-", 1)[1]) + 1
                except (IndexError, ValueError):
                    seq = Ticket.objects.filter(protocolo__startswith=prefix).count() + 1
            return f"{prefix}{seq:04d}"

    def montar_endereco(self) -> str:
        parts = []
        if self.logradouro:
            parts.append(self.logradouro.strip())
        if self.numero_fachada:
            parts.append(str(self.numero_fachada).strip())
        if self.complemento:
            parts.append(self.complemento.strip())
        loc = ""
        if self.bairro:
            loc = self.bairro.strip()
        if self.cidade:
            loc = f"{loc}, {self.cidade.strip()}" if loc else self.cidade.strip()
        if self.uf:
            uf = self.uf.strip().upper()
            loc = f"{loc} - {uf}" if loc else uf
        if loc:
            parts.append(loc)
        if self.cep:
            parts.append(self.cep.strip())
        return ", ".join(p for p in parts if p)

    def save(self, *args, **kwargs):
        if not self.protocolo:
            self.protocolo = self.gerar_protocolo()
        montado = self.montar_endereco()
        if montado:
            self.endereco_completo = montado
        if self.status in {StatusTicket.RESOLVIDO, StatusTicket.FECHADO} and not self.resolvido_em:
            self.resolvido_em = timezone.now()
        super().save(*args, **kwargs)

    @property
    def sla_minutos(self) -> float | None:
        if not self.primeiro_atendimento_em:
            return None
        delta = self.primeiro_atendimento_em - self.criado_em
        return round(delta.total_seconds() / 60, 1)

    @property
    def tempo_retorno_tratamento(self) -> str:
        return formatar_duracao(self.tempo_retorno_segundos)

    def iniciar_tratamento(self, user) -> None:
        """Abre o modal e inicia o cronômetro.

        Usa update condicional leve (sem SELECT FOR UPDATE + JOIN) — seguro no GET
        do modal. O lock pessimista fica nas ações POST de salvar/tratar.
        """
        agora = timezone.now()
        campos = ["resposta_iniciada_em", "atualizado_em"]
        self.resposta_iniciada_em = agora
        if not self.atendente_id and user is not None:
            self.atendente = user
            campos.append("atendente")
        self.save(update_fields=campos)

    def registrar_tempo_resposta(self) -> None:
        agora = timezone.now()
        self.resposta_salva_em = agora
        if self.tempo_retorno_segundos is None and self.resposta_iniciada_em:
            delta = agora - self.resposta_iniciada_em
            self.tempo_retorno_segundos = max(0, int(delta.total_seconds()))

    @property
    def aberto(self) -> bool:
        return self.status not in {
            StatusTicket.RESOLVIDO,
            StatusTicket.FECHADO,
            StatusTicket.CANCELADO,
        }

    # --- SLA dinâmico (Fase 4) ---
    SLA_CRITICO_SEGUNDOS = 15 * 60   # Elite / Urgente / Alta
    SLA_NORMAL_SEGUNDOS = 2 * 3600  # Normal / Baixa

    @property
    def prioridade_critica_sla(self) -> bool:
        """Elite (tipo) ou prioridade Urgente/Alta → SLA de 15 minutos."""
        if self.prioridade in {Prioridade.URGENTE, Prioridade.ALTA}:
            return True
        return self.tipo == TipoDemanda.PRIORIDADE_ELITE

    @property
    def sla_limite_segundos(self) -> int:
        return self.SLA_CRITICO_SEGUNDOS if self.prioridade_critica_sla else self.SLA_NORMAL_SEGUNDOS

    @property
    def is_sla_violado(self) -> bool:
        """True se Novo/Em análise/Retorno do parceiro e o prazo do SLA já passou."""
        if self.status not in {
            StatusTicket.NOVO,
            StatusTicket.EM_ANALISE,
            StatusTicket.RETORNO_PARCEIRO,
        }:
            return False
        inicio = self.criado_em
        if self.status == StatusTicket.RETORNO_PARCEIRO:
            inicio = self.retorno_parceiro_em or self.atualizado_em or self.criado_em
        if not inicio:
            return False
        idade = (timezone.now() - inicio).total_seconds()
        return idade > self.sla_limite_segundos

    @property
    def descricao_para_exibicao(self) -> str:
        """Prefere a versão revisada pela IA; cai no original se ainda não houver."""
        limpa = (self.descricao_limpa or "").strip()
        if limpa:
            return limpa
        return (self.descricao or "").strip()

    @property
    def tem_descricao_revisada(self) -> bool:
        return bool((self.descricao_limpa or "").strip())


class Mensagem(models.Model):
    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name="mensagens")
    autor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL
    )
    autor_nome = models.CharField(max_length=120, blank=True)
    interno = models.BooleanField(
        default=False, help_text="Se marcado, não aparece para o parceiro."
    )
    corpo = models.TextField()
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["criado_em"]

    def __str__(self) -> str:
        return f"Msg {self.ticket.protocolo} @ {self.criado_em:%d/%m %H:%M}"


class Anexo(models.Model):
    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name="anexos")
    arquivo = models.FileField(upload_to="anexos/%Y/%m/")
    nome_original = models.CharField(max_length=255, blank=True)
    enviado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL
    )
    criado_em = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return self.nome_original or self.arquivo.name

    @property
    def eh_imagem(self) -> bool:
        nome = f"{self.nome_original or ''} {getattr(self.arquivo, 'name', '') or ''}".lower()
        return any(nome.endswith(ext) for ext in (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"))

    def url_arquivo(self) -> str:
        try:
            return self.arquivo.url
        except Exception:
            return ""


class HistoricoArquivo(models.Model):
    """Auditoria/versionamento de arquivos (tickets, repositório, comunicados, Tradehub)."""

    class Acao(models.TextChoices):
        CRIADO = "CRIADO", "Criado"
        ATUALIZADO = "ATUALIZADO", "Atualizado"
        DELETADO = "DELETADO", "Deletado"

    class Origem(models.TextChoices):
        TICKET = "ticket", "Anexo de ticket"
        REPOSITORIO = "repositorio", "Repositório"
        COMUNICADO = "comunicado", "Comunicado"
        TRADEHUB = "tradehub", "Tradehub"

    content_type = models.ForeignKey(
        ContentType,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    object_id = models.PositiveIntegerField(null=True, blank=True, db_index=True)
    content_object = GenericForeignKey("content_type", "object_id")
    ticket = models.ForeignKey(
        "Ticket",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="historico_arquivos",
    )
    origem = models.CharField(
        max_length=20, choices=Origem.choices, default=Origem.TICKET, db_index=True
    )
    referencia_externa = models.CharField(
        max_length=500,
        blank=True,
        help_text="Caminho lógico fora do ORM (ex.: materiais/... no Tradehub).",
    )
    acao = models.CharField(max_length=20, choices=Acao.choices, db_index=True)
    nome_arquivo = models.CharField(max_length=255)
    nome_arquivo_novo = models.CharField(
        max_length=255,
        blank=True,
        help_text="Nome após substituição (ação ATUALIZADO).",
    )
    url_ou_caminho = models.CharField(
        max_length=500,
        help_text="Caminho arquivado (ou original) para download da versão histórica.",
    )
    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="historico_arquivos",
    )
    data_acao = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-data_acao", "-id"]
        verbose_name = "Histórico de arquivo"
        verbose_name_plural = "Históricos de arquivos"
        indexes = [
            models.Index(fields=["content_type", "object_id"]),
            models.Index(fields=["origem", "referencia_externa"]),
        ]

    def __str__(self) -> str:
        return f"{self.get_acao_display()} · {self.nome_arquivo} · {self.data_acao:%d/%m/%Y %H:%M}"


class ProblemaMobilidade(models.Model):
    """Catálogo de tipos de problema para a demanda de Mobilidade 5G."""

    nome = models.CharField(max_length=180, unique=True)
    ativo = models.BooleanField(default=True)
    ordem = models.PositiveIntegerField(default=0)
    criado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="problemas_mobilidade",
    )
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["ordem", "nome"]
        verbose_name = "Problema de mobilidade"
        verbose_name_plural = "Problemas com mobilidade"

    def __str__(self) -> str:
        return self.nome


class ProblemaChamadoTI(models.Model):
    """Catálogo de tipos de problema para a demanda Abrir chamado com TI."""

    nome = models.CharField(max_length=180, unique=True)
    ativo = models.BooleanField(default=True)
    ordem = models.PositiveIntegerField(default=0)
    criado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="problemas_chamado_ti",
    )
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["ordem", "nome"]
        verbose_name = "Problema chamado TI"
        verbose_name_plural = "Problemas chamado TI"

    def __str__(self) -> str:
        return self.nome


class Mascara(models.Model):
    """Templates padrão para encaminhar a outras áreas (ex.: Grupo Elite)."""

    nome = models.CharField(max_length=120)
    destino = models.CharField(
        max_length=120,
        help_text="Ex.: Grupo Elite, BO Agendamento, Suporte App",
    )
    tipos = models.CharField(
        max_length=255,
        blank=True,
        help_text="Códigos de tipo separados por vírgula; vazio = todos.",
    )
    template = models.TextField(
        help_text=(
            "Variáveis: {{protocolo}} {{parceiro}} {{pdv}} {{tipo}} {{pedido}} "
            "{{documento}} {{endereco}} {{cep}} {{fachada}} {{data}} {{turno}} "
            "{{data_2}} {{turno_2}} {{nome_cliente}} {{data_instalacao}} {{nome_gc}} "
            "{{descricao}} {{observacoes}} {{solicitante}} {{contato}} {{tt}} "
            "{{tt_vendedor}} {{tt_backoffice}} {{os}} {{sa}} {{tipo_pendencia}} "
            "{{recorrencia}} {{variacao_sem_slot}} {{cargo}} {{rg}} {{email}} "
            "{{tipo_problema}} {{problema_ti}} {{problema_mobilidade}} "
            "{{protocolo_atendimento}} {{orientado_config_rede}} {{orientado_config_apn}}"
        )
    )
    ativo = models.BooleanField(default=True)
    enviar_email = models.BooleanField(
        "Enviar por e-mail ao abrir a demanda",
        default=False,
        help_text="O especialista do PDV recebe esta máscara por e-mail quando a solicitação é registrada.",
    )
    enviar_whatsapp = models.BooleanField(
        "Enviar por WhatsApp ao abrir a demanda",
        default=False,
        help_text="O especialista do PDV recebe esta máscara por WhatsApp quando a solicitação é registrada (se não for admin).",
    )
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["nome"]
        verbose_name = "Máscara"
        verbose_name_plural = "Máscaras"

    def __str__(self) -> str:
        return self.nome

    def aplica_para(self, tipo: str) -> bool:
        if not self.tipos.strip():
            return True
        allowed = {t.strip() for t in self.tipos.split(",") if t.strip()}
        return tipo in allowed


class ConfigRespostaTipo(models.Model):
    """Campos de resposta exibidos ao tratar cada tipo de demanda."""

    tipo = models.CharField(
        max_length=40, unique=True, choices=TipoDemanda.choices, db_index=True
    )
    campos = models.JSONField(
        default=list,
        blank=True,
        help_text="Lista de campos: name, label, widget, required, ativo, help, placeholder.",
    )
    sincroniza_osab = models.BooleanField(
        "Resolver/fechar automaticamente pela OSAB",
        default=True,
        help_text=(
            "Ligado: ao importar/sincronizar a OSAB, tickets deste tipo viram Resolvido "
            "(pedido Concluído) ou Fechado (pedido Cancelado). Desligue para demandas "
            "pós-instalação (reparo, mobilidade…), que não se resolvem só porque o pedido foi concluído."
        ),
    )
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["tipo"]
        verbose_name = "Config. resposta por tipo"
        verbose_name_plural = "Configs resposta por tipo"

    def __str__(self) -> str:
        return self.get_tipo_display()

    def campos_ativos(self) -> list[dict]:
        return [c for c in (self.campos or []) if c.get("ativo", True)]


# Tipos que NÃO acompanham a situação do pedido na OSAB (valor inicial; o admin ajusta
# em Campos de resposta → tipo → "Resolver/fechar automaticamente pela OSAB").
TIPOS_SEM_SYNC_OSAB_PADRAO = frozenset(
    {TipoDemanda.REPARO.value, TipoDemanda.MOBILIDADE_5G_CHIP.value}
)


def tipos_sem_sync_osab() -> set[str]:
    """Tipos cujos tickets a OSAB não resolve/fecha sozinha.

    Usa a config do banco; tipo sem config ainda cai no padrão acima.
    """
    cfgs = dict(ConfigRespostaTipo.objects.values_list("tipo", "sincroniza_osab"))
    return {
        tipo
        for tipo in TipoDemanda.values
        if (not cfgs[tipo] if tipo in cfgs else tipo in TIPOS_SEM_SYNC_OSAB_PADRAO)
    }


class PerfilStaff(models.Model):
    class Papel(models.TextChoices):
        GESTOR = "gestor", "Admin"
        GERENCIA = "gerencia", "Gerência"
        ESPECIALISTA = "especialista", "Especialista"

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="perfil_staff",
    )
    papel = models.CharField(
        max_length=20,
        choices=Papel.choices,
        default=Papel.ESPECIALISTA,
        db_index=True,
    )
    fte = models.DecimalField(
        "FTE",
        max_digits=3,
        decimal_places=2,
        default=Decimal("1.00"),
        help_text="1.00 representa tempo integral e 0.5 representa meio período.",
    )
    whatsapp = models.CharField(
        "WhatsApp",
        max_length=40,
        blank=True,
        help_text="Número com DDI para receber as máscaras (especialista). Ex.: 5531999999999.",
    )
    gerencia = models.CharField(
        "Gerência",
        max_length=120,
        blank=True,
        db_index=True,
        help_text="Mesmo valor da coluna GERENCIA da OSAB. Meus/Outros só mostram PDVs desta gerência.",
    )

    class TipoDestinoMascara(models.TextChoices):
        PROPRIO = "proprio", "Para ele (WhatsApp do especialista)"
        GRUPO = "grupo", "Para algum grupo de WhatsApp"
        INDIVIDUAL = "individual", "Para um número individual"

    tipo_destino_mascara = models.CharField(
        "Destino da máscara",
        max_length=20,
        choices=TipoDestinoMascara.choices,
        default=TipoDestinoMascara.PROPRIO,
        help_text="Define para onde vai a máscara gerada para os tickets deste especialista.",
    )
    mascara_grupo = models.ForeignKey(
        "gestao.Destinatario",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
        help_text="Grupo de WhatsApp selecionado da lista de Destinatários.",
    )
    mascara_grupo_custom = models.CharField(
        "JID / nome do grupo",
        max_length=120,
        blank=True,
        help_text="JID ou identificador do grupo caso não esteja cadastrado na lista.",
    )
    mascara_numero = models.CharField(
        "Número individual (WhatsApp)",
        max_length=40,
        blank=True,
        help_text="Número com DDI, só dígitos. Ex.: 5531999999999.",
    )
    mascara_numero_nome = models.CharField(
        "Nome do contato individual",
        max_length=120,
        blank=True,
        help_text="Nome ou descrição do contato (opcional).",
    )

    class MotivoAusencia(models.TextChoices):
        FERIAS = "ferias", "Férias"
        DAY_OFF = "day_off", "Day off"
        LICENCA = "licenca", "Licença / atestado"
        OUTRO = "outro", "Outro"

    ausente = models.BooleanField(
        "Ausente",
        default=False,
        db_index=True,
        help_text=(
            "Continua sendo o especialista dos PDVs, mas os tickets também passam a cair "
            "na fila de quem vai cobrir."
        ),
    )
    ausencia_motivo = models.CharField(
        "Motivo da ausência",
        max_length=20,
        choices=MotivoAusencia.choices,
        blank=True,
    )
    ausente_ate = models.DateField(
        "Ausente até",
        null=True,
        blank=True,
        help_text="Último dia da ausência. Depois dessa data a cobertura encerra sozinha.",
    )
    cobertura = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="perfis_cobertos",
        verbose_name="Quem cobre",
        help_text=(
            "Especialista padrão da cobertura. PDVs com especialista próprio "
            "usam a regra cadastrada em cada parceiro."
        ),
    )

    class Meta:
        verbose_name = "Perfil interno"
        verbose_name_plural = "Perfis internos"

    def __str__(self) -> str:
        return f"{self.user} · {self.get_papel_display()}"

    def ausencia_vigente(self, hoje=None) -> bool:
        """Ausente, com cobertor definido e dentro do período informado (se houver)."""
        if not self.ausente:
            return False
        if not self.cobertura_id and not self.coberturas_parceiro.exists():
            return False
        if self.ausente_ate is None:
            return True
        hoje = hoje or timezone.localdate()
        return self.ausente_ate >= hoje

    def resumo_cobertura(self) -> str:
        """Nomes de quem cobre, sem repetir, para a lista de especialistas."""
        nomes = []
        vistos = set()
        regras = sorted(
            self.coberturas_parceiro.all(),
            key=lambda regra: (
                (regra.cobertura.get_full_name() or regra.cobertura.username).lower(),
                regra.cobertura_id,
            ),
        )
        for regra in regras:
            if regra.cobertura_id in vistos:
                continue
            vistos.add(regra.cobertura_id)
            nomes.append(regra.cobertura.get_full_name() or regra.cobertura.username)
        if self.cobertura_id and self.cobertura_id not in vistos:
            nomes.append(self.cobertura.get_full_name() or self.cobertura.username)
        return ", ".join(nomes)

    def obter_destino_mascara(self) -> dict:
        """Retorna dicionário com os dados do destino configurado para envio de máscaras."""
        tipo = self.tipo_destino_mascara or self.TipoDestinoMascara.PROPRIO

        if tipo == self.TipoDestinoMascara.GRUPO:
            if self.mascara_grupo:
                jid = (self.mascara_grupo.jid or "").strip()
                nome = self.mascara_grupo.nome
                return {
                    "tipo": "grupo",
                    "tipo_display": "Grupo WhatsApp",
                    "jid": jid,
                    "nome": nome,
                    "rotulo": f"Grupo: {nome} ({jid})",
                    "configurado": bool(jid),
                }
            elif self.mascara_grupo_custom:
                jid = self.mascara_grupo_custom.strip()
                nome = "Grupo WhatsApp"
                return {
                    "tipo": "grupo",
                    "tipo_display": "Grupo WhatsApp",
                    "jid": jid,
                    "nome": nome,
                    "rotulo": f"Grupo: {jid}",
                    "configurado": bool(jid),
                }

        elif tipo == self.TipoDestinoMascara.INDIVIDUAL:
            jid = (self.mascara_numero or "").strip()
            nome = (self.mascara_numero_nome or "").strip() or f"Contato {jid}"
            return {
                "tipo": "individual",
                "tipo_display": "Número individual",
                "jid": jid,
                "nome": nome,
                "rotulo": f"{nome} ({jid})" if jid else "Número individual (não informado)",
                "configurado": bool(jid),
            }

        # Padrão: "proprio" (WhatsApp do especialista)
        jid = (self.whatsapp or "").strip()
        nome = (self.user.get_full_name() or self.user.username).strip()
        return {
            "tipo": "proprio",
            "tipo_display": "Especialista",
            "jid": jid,
            "nome": f"Especialista {nome}",
            "rotulo": f"Especialista {nome} ({jid})" if jid else f"Especialista {nome} (sem WhatsApp)",
            "configurado": bool(jid),
        }


class CoberturaParceiro(models.Model):
    """Especialista que cobre um PDV enquanto o responsável estiver ausente."""

    perfil = models.ForeignKey(
        PerfilStaff,
        on_delete=models.CASCADE,
        related_name="coberturas_parceiro",
    )
    parceiro = models.ForeignKey(
        Parceiro,
        on_delete=models.CASCADE,
        related_name="coberturas_ausencia",
    )
    cobertura = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="parceiros_em_cobertura",
    )

    class Meta:
        verbose_name = "Cobertura de parceiro"
        verbose_name_plural = "Coberturas de parceiro"
        constraints = [
            models.UniqueConstraint(
                fields=["perfil", "parceiro"],
                name="uniq_cobertura_perfil_parceiro",
            )
        ]

    def __str__(self) -> str:
        return f"{self.parceiro_id} → {self.cobertura_id}"


class ContaAcesso(models.Model):
    """Flags de senha/MFA compartilhadas por equipe e PDV."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="conta_acesso",
    )
    must_change_password = models.BooleanField(default=False)
    password_alterado_em = models.DateTimeField(null=True, blank=True)
    mfa_obrigatorio = models.BooleanField(
        default=False,
        help_text="Reservado: TOTP para Admin/Gerência (não ativo nesta entrega).",
    )

    class Meta:
        verbose_name = "Conta de acesso"
        verbose_name_plural = "Contas de acesso"

    def __str__(self) -> str:
        return f"acesso:{self.user_id}"


class RegistroAcesso(models.Model):
    class Tipo(models.TextChoices):
        LOGIN_OK = "login_ok", "Login"
        LOGIN_FALHA = "login_falha", "Falha de login"
        RESET = "reset", "Reset de senha"
        TROCA = "troca", "Troca de senha"
        TROCA_OBRIGATORIA = "troca_obrigatoria", "Troca obrigatória"
        INATIVACAO = "inativacao", "Inativação"
        REATIVACAO = "reativacao", "Reativação"
        BLOQUEIO = "bloqueio", "Bloqueio por tentativas"

    tipo = models.CharField(max_length=32, choices=Tipo.choices, db_index=True)
    ator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="registros_acesso_feitos",
    )
    alvo = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="registros_acesso_recebidos",
    )
    username_tentativa = models.CharField(max_length=150, blank=True)
    ip = models.GenericIPAddressField(null=True, blank=True)
    detalhe = models.CharField(max_length=250, blank=True)
    criado_em = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-criado_em"]
        verbose_name = "Registro de acesso"
        verbose_name_plural = "Registros de acesso"

    def __str__(self) -> str:
        return f"{self.tipo} {self.criado_em:%d/%m %H:%M}"


def formatar_duracao(segundos: int | None) -> str:
    if segundos is None:
        return "—"
    segundos = max(0, int(segundos))
    horas, resto = divmod(segundos, 3600)
    minutos, segs = divmod(resto, 60)
    if horas:
        return f"{horas}h {minutos:02d}min"
    if minutos:
        return f"{minutos}min {segs:02d}s" if segs else f"{minutos} min"
    return f"{segs}s"


class Encaminhamento(models.Model):
    ticket = models.ForeignKey(
        Ticket, on_delete=models.CASCADE, related_name="encaminhamentos"
    )
    mascara = models.ForeignKey(
        Mascara, null=True, blank=True, on_delete=models.SET_NULL
    )
    destino = models.CharField(max_length=120)
    conteudo = models.TextField()
    criado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL
    )
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-criado_em"]


class ProcessoRepositorio(models.Model):
    """Runbook / playbook operacional para parceiros e equipe NIO."""

    class Canal(models.TextChoices):
        EMAIL = "email", "E-mail"
        DEMANDA = "demanda", "Abrir demanda no portal"
        LINK = "link", "Link externo"
        MANUAL = "manual", "Procedimento manual"
        MISTO = "misto", "Misto (e-mail + anexo + outros)"

    class Categoria(models.TextChoices):
        CADASTRO = "cadastro", "Cadastro"
        VIABILIDADE = "viabilidade", "Viabilidade"
        FINANCEIRO = "financeiro", "Financeiro / crédito"
        OPERACIONAL = "operacional", "Operacional"
        OUTRO = "outro", "Outro"

    slug = models.SlugField(max_length=120, unique=True)
    titulo = models.CharField(max_length=200)
    categoria = models.CharField(
        max_length=32, choices=Categoria.choices, default=Categoria.OPERACIONAL
    )
    resumo = models.CharField(
        max_length=280,
        blank=True,
        help_text="Texto curto para cards e listagens.",
    )
    finalidade = models.TextField(
        "Para que serve?",
        help_text="Objetivo do processo e quando o parceiro deve usá-lo.",
    )
    quando_usar = models.TextField(
        "Quando usar (sinais / gatilhos)",
        blank=True,
        help_text="Ex.: tela de erro no PAP, mensagem do sistema, etc.",
    )
    encaminhamento = models.TextField(
        "Encaminha para quem?",
        blank=True,
        help_text="Destino, área responsável ou fila.",
    )
    canal = models.CharField(
        max_length=20, choices=Canal.choices, default=Canal.EMAIL
    )
    email_destino = models.EmailField("E-mail destino", blank=True)
    email_cc_especialista = models.BooleanField(
        "Copiar especialista do PDV",
        default=False,
        help_text="Inclui o e-mail do especialista NIO vinculado ao parceiro (portal).",
    )
    email_cc_extra = models.CharField(
        "CC fixo",
        max_length=500,
        blank=True,
        help_text="E-mails adicionais separados por vírgula.",
    )
    requer_planilha = models.BooleanField("Exige planilha / formulário", default=False)
    instrucoes_planilha = models.TextField(
        "Instruções da planilha",
        blank=True,
        help_text="Como preencher e anexar no e-mail.",
    )
    passos = models.TextField(
        "Passo a passo",
        blank=True,
        help_text="Um passo por linha. Ex.: 1) Baixar formulário…",
    )
    tags = models.CharField(
        max_length=200,
        blank=True,
        help_text="Palavras-chave separadas por vírgula (busca).",
    )
    publico = models.BooleanField(
        "Visível no portal parceiro",
        default=True,
    )
    ordem = models.PositiveSmallIntegerField(default=0)
    ativo = models.BooleanField(default=True)
    criado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="processos_criados",
    )
    criado_em = models.DateTimeField(auto_now_add=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["ordem", "titulo"]
        verbose_name = "Processo (repositório)"
        verbose_name_plural = "Processos (repositório)"

    def __str__(self) -> str:
        return self.titulo

    def lista_tags(self) -> list[str]:
        return [t.strip() for t in self.tags.split(",") if t.strip()]


class ProcessoAnexo(models.Model):
    class Tipo(models.TextChoices):
        PLANILHA = "planilha", "Planilha / formulário"
        MODELO = "modelo", "Modelo / template"
        EVIDENCIA = "evidencia", "Exemplo / evidência"
        OUTRO = "outro", "Outro"

    processo = models.ForeignKey(
        ProcessoRepositorio, on_delete=models.CASCADE, related_name="anexos"
    )
    titulo = models.CharField(max_length=160)
    arquivo = models.FileField(upload_to="repositorio/%Y/%m/")
    tipo = models.CharField(max_length=20, choices=Tipo.choices, default=Tipo.OUTRO)
    ordem = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["ordem", "titulo"]

    def __str__(self) -> str:
        return self.titulo


class ProcessoLink(models.Model):
    processo = models.ForeignKey(
        ProcessoRepositorio, on_delete=models.CASCADE, related_name="links"
    )
    titulo = models.CharField(max_length=160)
    url = models.URLField(max_length=500)
    ordem = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["ordem", "titulo"]

    def __str__(self) -> str:
        return self.titulo


class ParceiroPraca(models.Model):
    """Praça de atuação do PDV para pré-preencher a cascata do card Rota."""

    parceiro = models.ForeignKey(
        Parceiro, on_delete=models.CASCADE, related_name="pracas_rota"
    )
    uf = models.CharField(max_length=2, db_index=True)
    cidade = models.CharField(max_length=120, db_index=True)
    bairro = models.CharField(max_length=120, blank=True)
    ativo = models.BooleanField(default=True, db_index=True)
    criado_em = models.DateTimeField(auto_now_add=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["uf", "cidade", "bairro"]
        verbose_name = "Praça do parceiro (Rota)"
        verbose_name_plural = "Praças do parceiro (Rota)"
        constraints = [
            models.UniqueConstraint(
                fields=["parceiro", "uf", "cidade", "bairro"],
                name="uniq_parceiro_praca_rota",
            )
        ]

    def __str__(self) -> str:
        base = f"{self.uf} · {self.cidade}"
        return f"{base} · {self.bairro}" if self.bairro else base


class PlanejamentoSemanalRota(models.Model):
    class StatusAlerta(models.TextChoices):
        OK = "ok", "OK"
        ABAIXO = "abaixo", "Abaixo"
        CRITICO = "critico", "Crítico"

    parceiro = models.ForeignKey(
        Parceiro, on_delete=models.CASCADE, related_name="planejamentos_rota"
    )
    semana_inicio = models.DateField(
        help_text="Segunda-feira (ISO) da semana de referência.",
        db_index=True,
    )
    vendas_planejadas = models.PositiveIntegerField()
    meta_referencia = models.PositiveIntegerField(
        default=0,
        help_text="Snapshot da meta semanal corporativa no momento do registro.",
    )
    status_alerta = models.CharField(
        max_length=16,
        choices=StatusAlerta.choices,
        default=StatusAlerta.OK,
    )
    criado_por = models.ForeignKey(
        ContatoParceiro,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="planejamentos_rota",
    )
    criado_em = models.DateTimeField(auto_now_add=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-semana_inicio"]
        verbose_name = "Planejamento semanal (Rota)"
        verbose_name_plural = "Planejamentos semanais (Rota)"
        constraints = [
            models.UniqueConstraint(
                fields=["parceiro", "semana_inicio"],
                name="uniq_planejamento_rota_parceiro_semana",
            )
        ]

    def __str__(self) -> str:
        return f"{self.parceiro.codigo_pdv} · sem {self.semana_inicio}"

    @property
    def desvio_pct(self) -> float | None:
        if not self.meta_referencia:
            return None
        return round(
            100.0 * (self.vendas_planejadas - self.meta_referencia) / self.meta_referencia,
            1,
        )


class CheckinRotaDiaria(models.Model):
    class TipoRota(models.TextChoices):
        PRESENCIAL = "PRESENCIAL", "Presencial"
        PAP = "PAP", "PAP"
        DIGITAL = "DIGITAL", "Digital"
        MISTO = "MISTO", "Misto"

    class AtuacaoEquipe(models.TextChoices):
        PAP = "PAP", "PAP"
        DIGITAL = "DIGITAL", "Digital"
        MISTO = "MISTO", "Misto"

    parceiro = models.ForeignKey(
        Parceiro, on_delete=models.CASCADE, related_name="checkins_rota"
    )
    data = models.DateField(db_index=True)
    tipo_rota = models.CharField(max_length=16, choices=TipoRota.choices)
    qtd_vendedores = models.PositiveIntegerField()
    qtd_equipes = models.PositiveIntegerField(default=1)
    equipes = models.JSONField(default=list, blank=True)
    qtd_contratacoes = models.PositiveIntegerField(default=0)
    qtd_desligamentos = models.PositiveIntegerField(default=0)
    planejamento_vb_dia = models.PositiveIntegerField(
        default=0,
        help_text="Planejamento absoluto de VBs do dia.",
    )
    horario_inicio = models.TimeField(
        null=True,
        blank=True,
        help_text="Horário de começo da rota.",
    )
    horario_fim = models.TimeField(
        null=True,
        blank=True,
        help_text="Horário final da rota.",
    )
    mesma_rota = models.BooleanField(
        default=True,
        help_text="Várias equipes PAP/mistas no mesmo UF/cidade/bairro.",
    )
    dividir_bairros = models.BooleanField(
        default=False,
        help_text="Uma equipe PAP/mista atuando em mais de um bairro no dia.",
    )
    uf = models.CharField(max_length=2, blank=True)
    cidade = models.CharField(max_length=120, blank=True)
    bairro = models.CharField(max_length=120, blank=True)
    hp_livres = models.PositiveIntegerField(null=True, blank=True)
    faixa_credito = models.CharField(max_length=80, blank=True)
    alerta_dfv = models.CharField(max_length=255, blank=True)
    dfv_payload = models.JSONField(default=dict, blank=True)
    planejamento = models.ForeignKey(
        PlanejamentoSemanalRota,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="checkins",
    )
    criado_por = models.ForeignKey(
        ContatoParceiro,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="checkins_rota",
    )
    criado_por_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="checkins_rota_user",
    )
    criado_em = models.DateTimeField(auto_now_add=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-data", "-atualizado_em"]
        verbose_name = "Check-in diário (Rota)"
        verbose_name_plural = "Check-ins diários (Rota)"
        constraints = [
            models.UniqueConstraint(
                fields=["parceiro", "data"],
                name="uniq_checkin_rota_parceiro_data",
            )
        ]

    def __str__(self) -> str:
        return f"{self.parceiro.codigo_pdv} · {self.data} · {self.tipo_rota}"


class SolicitacaoVertical(models.Model):
    class Status(models.TextChoices):
        SEM_TRATAMENTO = "SEM_TRATAMENTO", "Sem tratamento"
        EM_CADASTRO = "EM_CADASTRO", "Em cadastro"
        EM_PROJETO = "EM_PROJETO", "Em Projeto"
        EM_EXECUCAO = "EM_EXECUCAO", "Em Execução"
        CONCLUIDA = "CONCLUIDA", "Concluída"
        CANCELADA = "CANCELADA", "Cancelada"
        ARQUIVADA = "ARQUIVADA", "Arquivada"

    class Infraestrutura(models.TextChoices):
        SUBTERRANEA = "SUBTERRANEA", "Subterrânea"
        AEREA = "AEREA", "Aérea (Poste)"
        MISTA = "MISTA", "Mista"

    nome_condominio = models.CharField(max_length=255)
    nome_sindico = models.CharField(max_length=255)
    contato_sindico = models.CharField(max_length=20)
    cep = models.CharField(max_length=9)
    logradouro = models.CharField(max_length=255, blank=True)
    numero = models.CharField(max_length=20)
    bairro = models.CharField(max_length=100, blank=True)
    cidade = models.CharField(max_length=100, blank=True)
    uf = models.CharField(max_length=2, blank=True)
    latitude = models.CharField(max_length=50, blank=True)
    longitude = models.CharField(max_length=50, blank=True)
    infraestrutura_tipo = models.CharField(
        max_length=50, choices=Infraestrutura.choices, default=Infraestrutura.SUBTERRANEA
    )
    possui_shaft_dg = models.BooleanField(default=False)
    total_hps = models.IntegerField(default=0)
    pre_venda_minima = models.IntegerField(default=0)
    arquivo_carta = models.FileField(
        upload_to="vertical/carta/%Y/%m/", blank=True
    )
    arquivo_fachada = models.FileField(
        upload_to="vertical/fachada/%Y/%m/", blank=True
    )
    destinatarios_resumo = models.TextField(blank=True)
    status = models.CharField(
        max_length=50, choices=Status.choices, default=Status.SEM_TRATAMENTO, db_index=True
    )
    observacao = models.TextField(blank=True)
    parceiro = models.ForeignKey(
        Parceiro,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="solicitacoes_vertical",
    )
    criado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="solicitacoes_vertical",
    )
    contato = models.ForeignKey(
        ContatoParceiro,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="solicitacoes_vertical",
        help_text="Contato do PDV que estava logado no portal.",
    )
    data_criacao = models.DateTimeField(auto_now_add=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-data_criacao"]
        verbose_name = "Solicitação Projeto Vertical"
        verbose_name_plural = "Solicitações Projeto Vertical"

    def __str__(self) -> str:
        return f"{self.nome_condominio} ({self.status})"


class BlocoVertical(models.Model):
    solicitacao = models.ForeignKey(
        SolicitacaoVertical, on_delete=models.CASCADE, related_name="blocos"
    )
    nome_bloco = models.CharField(max_length=100)
    andares = models.IntegerField()
    unidades_por_andar = models.IntegerField()
    total_hps_bloco = models.IntegerField()
    # Vínculo 1:1 com obra SmartRiser — evita recriar obra com o mesmo complemento
    vtop_obra_id = models.CharField(max_length=32, blank=True, default="")
    vtop_etapa = models.PositiveSmallIntegerField(null=True, blank=True)
    vtop_sincronizado_em = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["nome_bloco"]
        verbose_name = "Bloco (Projeto Vertical)"
        verbose_name_plural = "Blocos (Projeto Vertical)"

    def __str__(self) -> str:
        return f"{self.nome_bloco} · {self.total_hps_bloco} HPs"


class Comunicado(models.Model):
    class Publico(models.TextChoices):
        PARCEIROS = "parceiros", "Parceiros (PDV)"
        EQUIPE = "equipe", "Equipe interna"
        TODOS = "todos", "Parceiros e equipe"

    titulo = models.CharField("Título", max_length=180)
    corpo = models.TextField("Comunicado")
    ativo = models.BooleanField(
        default=True,
        help_text="Se desmarcado, deixa de aparecer no login e no sininho.",
    )
    publico = models.CharField(
        "Público",
        max_length=20,
        choices=Publico.choices,
        default=Publico.PARCEIROS,
        db_index=True,
    )
    publicado_em = models.DateTimeField(null=True, blank=True, db_index=True)
    criado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="comunicados_criados",
    )
    criado_em = models.DateTimeField(auto_now_add=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-publicado_em", "-criado_em"]
        verbose_name = "Comunicado"
        verbose_name_plural = "Comunicados"

    def __str__(self) -> str:
        return self.titulo

    def save(self, *args, **kwargs):
        if self.ativo and self.publicado_em is None:
            self.publicado_em = timezone.now()
        super().save(*args, **kwargs)


class ComunicadoLeitura(models.Model):
    comunicado = models.ForeignKey(
        Comunicado, on_delete=models.CASCADE, related_name="leituras"
    )
    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="comunicado_leituras",
    )
    entendeu = models.BooleanField(default=True)
    ticket = models.ForeignKey(
        Ticket,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="comunicado_leituras",
    )
    lido_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["comunicado", "usuario"],
                name="uniq_comunicado_usuario_leitura",
            ),
        ]
        ordering = ["-lido_em"]
        verbose_name = "Leitura de comunicado"
        verbose_name_plural = "Leituras de comunicados"

    def __str__(self) -> str:
        estado = "entendeu" if self.entendeu else "não entendeu"
        return f"{self.usuario} · {self.comunicado} ({estado})"


class ComunicadoAnexo(models.Model):
    comunicado = models.ForeignKey(
        Comunicado, on_delete=models.CASCADE, related_name="anexos"
    )
    arquivo = models.FileField(upload_to="comunicados/%Y/%m/")
    nome_original = models.CharField(max_length=255, blank=True)
    enviado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="comunicado_anexos",
    )
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["criado_em", "id"]
        verbose_name = "Anexo de comunicado"
        verbose_name_plural = "Anexos de comunicados"

    def __str__(self) -> str:
        return self.nome_original or self.arquivo.name

    @property
    def nome_exibicao(self) -> str:
        return self.nome_original or self.arquivo.name.rsplit("/", 1)[-1]

    @property
    def eh_imagem(self) -> bool:
        nome = self.nome_exibicao.lower()
        return any(
            nome.endswith(ext)
            for ext in (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp")
        )


@receiver(post_delete, sender=ComunicadoAnexo)
def apagar_arquivo_comunicado(sender, instance, **kwargs):
    arquivo = getattr(instance, "arquivo", None)
    if arquivo:
        arquivo.delete(save=False)


class GuiaPendencia(models.Model):
    """
    Guia de Orientações sobre as pendências geradas para o parceiro.
    """
    codigo = models.CharField("Código", max_length=50, blank=True)
    descricao = models.CharField("Descrição", max_length=255)
    quando_acontece = models.TextField("Quando acontece", blank=True)
    esteira = models.CharField("Esteira", max_length=100, blank=True)
    agendavel = models.CharField("Pendência Agendável", max_length=50, blank=True)
    elegivel_mem_crv = models.CharField("Elegível ao MEM CRV?", max_length=50, blank=True)
    elegivel_pav = models.CharField("Elegível a PAV (PA Virtual)?", max_length=50, blank=True)
    tratamento_humano_discador = models.CharField("Elegível ao tratamento humano (discador|preview)", max_length=50, blank=True)
    tratamento_humano_whatsapp = models.CharField("Elegível ao tratamento Humano (whatsapp)", max_length=50, blank=True)
    nota = models.TextField("Nota", blank=True)

    class Meta:
        ordering = ["codigo", "descricao"]
        verbose_name = "Guia de Pendência"
        verbose_name_plural = "Guias de Pendência"

    def __str__(self) -> str:
        return f"{self.codigo} - {self.descricao}"


class ConviteReuniao(models.Model):
    """Link de reunião enviado ao WhatsApp do especialista logado."""

    class Status(models.TextChoices):
        ENVIADO = "enviado", "Enviado"
        ERRO = "erro", "Erro"

    especialista = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="convites_reuniao",
    )
    assunto = models.CharField(max_length=160)
    inicio = models.DateTimeField()
    link = models.URLField(max_length=500)
    destino_jid = models.CharField(max_length=40, blank=True)
    mensagem = models.TextField()
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.ERRO,
        db_index=True,
    )
    erro = models.TextField(blank=True)
    syncwa_message_id = models.CharField(max_length=80, blank=True)
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-criado_em"]
        verbose_name = "Convite de reunião"
        verbose_name_plural = "Convites de reunião"
        indexes = [
            models.Index(fields=["especialista", "-criado_em"], name="convite_reuniao_user_criado"),
        ]

    def __str__(self) -> str:
        return f"{self.assunto} · {self.get_status_display()}"


class BkoCompetencia(models.Model):
    """Competência mensal do Projeto BKO (Canal Local + status de apuração)."""

    class Status(models.TextChoices):
        ABERTA = "aberta", "Aberta"
        FECHADA = "fechada", "Fechada"

    anomes = models.IntegerField(
        unique=True,
        help_text="Competência AAAAMM.",
        db_index=True,
    )
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.ABERTA,
        db_index=True,
    )
    canal_spd = models.FloatField("Canal Local · SPD %", null=True, blank=True)
    canal_fpd = models.FloatField("Canal Local · FPD %", null=True, blank=True)
    canal_match = models.FloatField("Canal Local · Match Serasa %", null=True, blank=True)
    canal_aproveitamento = models.FloatField(
        "Canal Local · Aproveitamento %", null=True, blank=True
    )
    canal_churn = models.FloatField("Canal Local · Churn M3 Vol %", null=True, blank=True)
    estatisticas_z = models.JSONField(
        default=dict,
        blank=True,
        help_text="μ/σ da rede por indicador (Matriz Score Qualidade) e do score G.",
    )
    criado_em = models.DateTimeField(auto_now_add=True)
    atualizado_em = models.DateTimeField(auto_now=True)
    fechado_em = models.DateTimeField(null=True, blank=True)
    fechado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="bko_competencias_fechadas",
    )

    class Meta:
        ordering = ["-anomes"]
        verbose_name = "Competência BKO"
        verbose_name_plural = "Competências BKO"

    def __str__(self) -> str:
        return f"BKO {self.anomes} ({self.get_status_display()})"

    @property
    def label(self) -> str:
        a = int(self.anomes or 0)
        return f"{a % 100:02d}/{a // 100}" if a >= 100001 else str(self.anomes)


class BkoAvaliacaoParceiro(models.Model):
    """Snapshot mensal de indicadores e pontos BKO por PDV."""

    class Faixa(models.TextChoices):
        EXCELENTE = "excelente", "Excelente"
        ADEQUADO = "adequado", "Adequado"
        ATENCAO = "atencao", "Atenção"
        CRITICO = "critico", "Crítico"
        GRAVE = "grave", "Grave"
        PENDENTE = "pendente", "Pendente"

    class Origem(models.TextChoices):
        AUTO = "auto", "Automático"
        MANUAL = "manual", "Manual"
        VAZIO = "vazio", "Não informado"

    competencia = models.ForeignKey(
        BkoCompetencia,
        on_delete=models.CASCADE,
        related_name="avaliacoes",
    )
    parceiro = models.ForeignKey(
        Parceiro,
        on_delete=models.CASCADE,
        related_name="avaliacoes_bko",
    )
    spd_pct = models.FloatField(null=True, blank=True)
    fpd_pct = models.FloatField(null=True, blank=True)
    match_pct = models.FloatField(null=True, blank=True)
    aproveitamento_pct = models.FloatField(null=True, blank=True)
    churn_m3_vol_pct = models.FloatField(null=True, blank=True)
    pts_spd = models.FloatField(default=0)
    pts_fpd = models.FloatField(default=0)
    pts_match = models.FloatField(default=0)
    pts_aproveitamento = models.FloatField(default=0)
    pts_churn = models.FloatField(default=0)
    aderencia_pct = models.FloatField(default=0, db_index=True)
    faixa = models.CharField(
        max_length=16,
        choices=Faixa.choices,
        default=Faixa.PENDENTE,
        db_index=True,
    )
    completo = models.BooleanField(default=False)
    origem_spd = models.CharField(
        max_length=10, choices=Origem.choices, default=Origem.VAZIO
    )
    origem_fpd = models.CharField(
        max_length=10, choices=Origem.choices, default=Origem.VAZIO
    )
    origem_match = models.CharField(
        max_length=10, choices=Origem.choices, default=Origem.VAZIO
    )
    origem_aproveitamento = models.CharField(
        max_length=10, choices=Origem.choices, default=Origem.VAZIO
    )
    origem_churn = models.CharField(
        max_length=10, choices=Origem.choices, default=Origem.VAZIO
    )
    observacao = models.TextField(blank=True)
    ajustado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="bko_avaliacoes_ajustadas",
    )
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-aderencia_pct", "parceiro__nome"]
        verbose_name = "Avaliação BKO"
        verbose_name_plural = "Avaliações BKO"
        constraints = [
            models.UniqueConstraint(
                fields=["competencia", "parceiro"],
                name="uniq_bko_avaliacao_competencia_parceiro",
            )
        ]

    def __str__(self) -> str:
        return f"{self.parceiro} · {self.competencia.anomes} · {self.aderencia_pct:.1f}%"


class CampanhaFormulario(models.Model):
    """Campanha de formulário fixo (ex.: plano de operação dezembro)."""

    titulo = models.CharField(max_length=180)
    slug = models.SlugField(max_length=80, unique=True)
    descricao = models.TextField(blank=True)
    ativo = models.BooleanField(default=True, db_index=True)
    ano = models.PositiveIntegerField(default=2026)
    data_inicio = models.DateField()
    data_fim = models.DateField()
    criado_em = models.DateTimeField(auto_now_add=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-ativo", "-data_inicio"]
        verbose_name = "Campanha de formulário"
        verbose_name_plural = "Campanhas de formulário"

    def __str__(self) -> str:
        return self.titulo

    def datas_operacao(self) -> list:
        from datetime import timedelta

        dias = []
        atual = self.data_inicio
        while atual <= self.data_fim:
            dias.append(atual)
            atual += timedelta(days=1)
        return dias

    def datas_periodo(self, inicio_dia: int, fim_dia: int) -> list:
        return [d for d in self.datas_operacao() if inicio_dia <= d.day <= fim_dia]

    def datas_01_20(self) -> list:
        return self.datas_periodo(1, 20)

    def datas_21_31(self) -> list:
        return self.datas_periodo(21, 31)


class PlanoOperacaoResposta(models.Model):
    class Status(models.TextChoices):
        RASCUNHO = "rascunho", "Rascunho"
        ENVIADO = "enviado", "Enviado"
        AJUSTAR = "ajustar", "Aprimorar"
        REENVIADO = "reenviado", "Atualizado"
        APROVADO = "aprovado", "Aprovado"  # legado; UI v1 não usa

    campanha = models.ForeignKey(
        CampanhaFormulario,
        on_delete=models.CASCADE,
        related_name="respostas",
    )
    parceiro = models.ForeignKey(
        Parceiro,
        on_delete=models.CASCADE,
        related_name="planos_operacao",
    )
    contato = models.ForeignKey(
        ContatoParceiro,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="planos_operacao",
    )
    preenchido_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="planos_operacao_preenchidos",
    )
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.RASCUNHO,
        db_index=True,
    )
    escala_diaria = models.JSONField(default=dict, blank=True)
    metas_vb_du = models.JSONField(default=dict, blank=True)
    # Legado v0 (texto livre); v1 usa acoes_01_20 / acoes_21_31.
    acoes_presenca = models.TextField(blank=True)
    acoes_produtividade = models.TextField(blank=True)
    acoes_01_20 = models.JSONField(default=list, blank=True)
    acoes_21_31 = models.JSONField(default=list, blank=True)
    responsavel_nome = models.CharField(max_length=120, blank=True)
    responsavel_funcao = models.CharField(max_length=120, blank=True)
    responsavel_contato = models.CharField(max_length=40, blank=True)
    responsavel_substituto = models.CharField(max_length=180, blank=True)
    compromisso_confirmado = models.BooleanField(default=False)
    compromisso_em = models.DateTimeField(null=True, blank=True)
    parecer_especialista = models.TextField(blank=True)
    checkpoint = models.JSONField(default=dict, blank=True)
    reforco_18_12 = models.JSONField(default=dict, blank=True)
    revisado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="planos_operacao_revisados",
    )
    revisado_em = models.DateTimeField(null=True, blank=True)
    enviado_em = models.DateTimeField(null=True, blank=True)
    criado_em = models.DateTimeField(auto_now_add=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-atualizado_em"]
        verbose_name = "Plano de operação (resposta)"
        verbose_name_plural = "Planos de operação (respostas)"
        constraints = [
            models.UniqueConstraint(
                fields=["campanha", "parceiro"],
                name="uniq_plano_operacao_campanha_parceiro",
            )
        ]

    def __str__(self) -> str:
        return f"{self.parceiro} · {self.campanha} · {self.status}"

    @property
    def pode_editar_parceiro(self) -> bool:
        # v1: sem aprovação formal — parceiro pode atualizar enquanto a campanha existir.
        return True


from tickets.consultas.vtal_models import (  # noqa: E402, F401
    VtalDadosViabilidade,
    VtalFonteDados,
    VtalSystemStatus,
)
