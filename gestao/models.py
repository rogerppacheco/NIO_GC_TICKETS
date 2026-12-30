from __future__ import annotations

from django.conf import settings
from django.db import models


class GestaoConfig(models.Model):
    chave = models.CharField(max_length=80, unique=True)
    valor = models.CharField(max_length=500, blank=True)

    class Meta:
        verbose_name = "Configuração de gestão"
        verbose_name_plural = "Configurações de gestão"

    def __str__(self) -> str:
        return f"{self.chave}={self.valor}"


class LoteImportacao(models.Model):
    class Tipo(models.TextChoices):
        SYSMAP = "sysmap", "Sysmap / Supply"
        OSAB = "osab", "OSAB"
        FPD = "fpd", "FPD"
        CHURN = "churn", "Churn"
        COMISSIONAMENTO = "comissionamento", "Comissionamento"
        TAREFAS = "tarefas", "Tarefas"
        VENDA_INDEVIDA = "venda_indevida", "Venda indevida"
        RECOMPRA = "recompra", "Recompra"
        GDP = "gdp", "GDP / praças BTU"
        METAS = "metas", "Metas (acompanhamento)"
        PARCIAL = "parcial", "Parcial de vendas"

    tipo = models.CharField(max_length=20, choices=Tipo.choices, db_index=True)
    arquivo_nome = models.CharField(max_length=255)
    arquivo = models.FileField(
        upload_to="gestao_lotes/%Y/%m/",
        blank=True,
        help_text="Arquivo original da importação (usado p.ex. para base detalhada do Churn).",
    )
    ok = models.BooleanField(default=True)
    erro = models.TextField(blank=True)
    resumo = models.JSONField(default=dict, blank=True)
    criado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="lotes_gestao",
    )
    gerencia = models.CharField("Gerência", max_length=120, blank=True, db_index=True)
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-criado_em"]
        verbose_name = "Lote de importação"
        verbose_name_plural = "Lotes de importação"

    def __str__(self) -> str:
        if self.gerencia:
            return f"{self.get_tipo_display()} · {self.gerencia} · {self.arquivo_nome}"
        return f"{self.get_tipo_display()} · {self.arquivo_nome}"

    @classmethod
    def da_gerencia(cls, gerencia: str = ""):
        """Lotes da gerência ativa. Vazio = todas (seletor 'Todas')."""
        qs = cls.objects.select_related("criado_por")
        gerencia = (gerencia or "").strip()
        if gerencia:
            qs = qs.filter(gerencia__iexact=gerencia)
        return qs


class CadastroTerceiro(models.Model):
    chave_acesso = models.CharField(max_length=50, unique=True, db_index=True)
    nome_terceiro = models.CharField(max_length=200, blank=True)
    cpf = models.CharField(max_length=30, blank=True)
    email = models.CharField(max_length=200, blank=True)
    razao_social = models.CharField(max_length=200, blank=True, db_index=True)
    parceiro = models.ForeignKey(
        "tickets.Parceiro",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="terceiros",
    )
    vinculo = models.CharField(max_length=50, blank=True)
    cargo_funcao = models.CharField(max_length=100, blank=True)
    situacao_empresa = models.CharField(max_length=50, blank=True)
    situacao_funcional = models.CharField(max_length=80, blank=True)
    situacao_contrato = models.CharField(max_length=50, blank=True)
    data_alocacao = models.DateField(null=True, blank=True)
    data_desalocacao = models.DateField(null=True, blank=True)
    data_inativacao = models.DateField(null=True, blank=True)
    ativo = models.BooleanField(default=False, db_index=True)
    data_referencia = models.DateField(null=True, blank=True)
    data_importacao = models.DateTimeField(auto_now_add=True)
    data_atualizacao = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["nome_terceiro", "chave_acesso"]
        verbose_name = "Terceiro (Sysmap)"
        verbose_name_plural = "Terceiros (Sysmap)"

    def __str__(self) -> str:
        return f"{self.chave_acesso} · {self.nome_terceiro}"


class VendaOSAB(models.Model):
    pedido = models.CharField(max_length=100, unique=True, db_index=True)
    dt_ref = models.DateTimeField(null=True, blank=True, db_index=True)
    matricula_vendedor = models.CharField(max_length=100, blank=True, db_index=True)
    nome_vendedor = models.CharField(max_length=200, blank=True)
    pdv_nome = models.CharField(max_length=150, db_index=True)
    nm_gc = models.CharField("Nome do GC (OSAB)", max_length=120, blank=True, db_index=True)
    pdv_sap = models.CharField("PDV_SAP", max_length=32, blank=True, db_index=True)
    parceiro = models.ForeignKey(
        "tickets.Parceiro",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="vendas_osab",
    )
    data_abertura = models.DateTimeField(null=True, blank=True, db_index=True)
    data_fechamento = models.DateTimeField(null=True, blank=True)
    situacao = models.CharField(max_length=200, blank=True)
    velocidade = models.CharField(max_length=100, blank=True)
    oferta = models.CharField(max_length=200, blank=True)
    meio_pagamento = models.CharField(max_length=100, blank=True)
    municipio = models.CharField("Município / praça", max_length=120, blank=True, db_index=True)
    gerencia = models.CharField("Gerência (OSAB)", max_length=120, blank=True, db_index=True)
    numero_ba = models.CharField(
        "SA da instalação (numero_ba)",
        max_length=40,
        blank=True,
        db_index=True,
    )
    data_importacao = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-data_abertura"]
        verbose_name = "Venda OSAB"
        verbose_name_plural = "Vendas OSAB"

    def __str__(self) -> str:
        return self.pedido


class PracaBTU(models.Model):
    class Fonte(models.TextChoices):
        GDP = "gdp", "GDP"
        MANUAL = "manual", "Manual"

    nome = models.CharField("Município / praça", max_length=120)
    nome_norm = models.CharField(max_length=120, unique=True, db_index=True)
    uf = models.CharField(max_length=2, blank=True, db_index=True)
    cod_ibge = models.CharField(max_length=16, blank=True)
    portfolio = models.CharField(max_length=40, blank=True)
    fonte = models.CharField(
        max_length=12, choices=Fonte.choices, default=Fonte.MANUAL, db_index=True
    )
    ativo = models.BooleanField(default=True, db_index=True)
    criado_em = models.DateTimeField(auto_now_add=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["uf", "nome"]
        verbose_name = "Praça BTU"
        verbose_name_plural = "Praças BTU"

    def __str__(self) -> str:
        if self.uf:
            return f"{self.uf} · {self.nome}"
        return self.nome


class AnaliseCapilaridade(models.Model):
    data_analise = models.DateField()
    ano_referencia = models.IntegerField(db_index=True)
    mes_referencia = models.IntegerField(db_index=True)
    matricula_vendedor = models.CharField(max_length=100, db_index=True)
    nome_vendedor = models.CharField(max_length=200, blank=True)
    pdv_nome = models.CharField(max_length=150, db_index=True)
    parceiro = models.ForeignKey(
        "tickets.Parceiro",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="analises_capilaridade",
    )
    dias_sem_vender = models.IntegerField(null=True, blank=True)
    status = models.CharField(max_length=50)
    ultima_venda = models.DateTimeField(null=True, blank=True)
    sem_venda_osab = models.BooleanField(default=False)

    class Meta:
        ordering = ["pdv_nome", "matricula_vendedor"]
        indexes = [
            models.Index(fields=["ano_referencia", "mes_referencia"]),
        ]
        verbose_name = "Análise de capilaridade"
        verbose_name_plural = "Análises de capilaridade"


class MetaCapilaridade(models.Model):
    parceiro = models.ForeignKey(
        "tickets.Parceiro",
        on_delete=models.CASCADE,
        related_name="metas_capilaridade",
    )
    ano = models.IntegerField()
    mes = models.IntegerField()
    meta_vendedores = models.IntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["parceiro", "ano", "mes"],
                name="uniq_meta_cap_parceiro_periodo",
            )
        ]
        verbose_name = "Meta de capilaridade"
        verbose_name_plural = "Metas de capilaridade"


class ConfiguracaoOSAB(models.Model):
    parceiro = models.ForeignKey(
        "tickets.Parceiro",
        on_delete=models.CASCADE,
        related_name="configs_osab",
    )
    ano = models.IntegerField()
    mes = models.IntegerField()
    meta_vl = models.IntegerField(default=0)
    du_vl = models.FloatField(default=0)
    meta_gross = models.IntegerField(default=0)
    du_gross = models.FloatField(default=0)
    plano_dia = models.FloatField(
        default=0,
        help_text="Plano do dia (VB) usado no parcial quando o PDV não vem no Excel.",
    )
    plano_dia_fixo = models.BooleanField(
        default=False,
        help_text="Se marcado, o Excel do parcial não altera o Plano dia (definido pelo especialista).",
    )
    pesos_diarios_vl = models.TextField(blank=True)
    pesos_diarios_gross = models.TextField(blank=True)
    comissao_500 = models.IntegerField(default=0)
    comissao_700 = models.IntegerField(default=0)
    comissao_1000 = models.IntegerField(default=0)
    tem_bonus = models.BooleanField(default=False)
    comissao_bonus = models.IntegerField(default=0)
    tem_bonus_m10 = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["parceiro", "ano", "mes"],
                name="uniq_config_osab_parceiro_periodo",
            )
        ]
        verbose_name = "Configuração OSAB"
        verbose_name_plural = "Configurações OSAB"


class PoliticaComissao(models.Model):
    """Anexo II PAP (13/08/2026): comissão nominal por plano, BTU e SVAs."""

    vigencia = models.DateField(default="2026-08-13")
    canal = models.CharField(max_length=20, default="PAP")
    comissao_400 = models.IntegerField(default=120)
    comissao_400_btu = models.IntegerField(default=0)
    comissao_500 = models.IntegerField(default=350)
    comissao_500_btu = models.IntegerField(default=0)
    comissao_600 = models.IntegerField(default=350)
    comissao_600_btu = models.IntegerField(default=245)
    comissao_800 = models.IntegerField(default=450)
    comissao_800_btu = models.IntegerField(default=450)
    comissao_1000 = models.IntegerField(default=550)
    comissao_1000_btu = models.IntegerField(default=550)
    comissao_1000_mesh = models.IntegerField(default=385)
    comissao_1000_mesh_btu = models.IntegerField(default=385)
    comissao_fixo = models.IntegerField(default=30)
    comissao_globoplay_anuncios = models.IntegerField(default=23)
    comissao_globoplay_premium = models.IntegerField(default=40)
    comissao_max = models.IntegerField(default=40)
    comissao_paramount = models.IntegerField(default=28)
    nmei_400 = models.IntegerField(default=120)
    nmei_500 = models.IntegerField(default=100)
    nmei_600 = models.IntegerField(default=100)
    nmei_800 = models.IntegerField(default=150)
    nmei_1000 = models.IntegerField(default=150)
    bonus_m10 = models.IntegerField(default=150)
    faixa_m10_alta = models.IntegerField(default=70)
    faixa_m10_media = models.IntegerField(default=50)
    faixa_m10_baixa = models.IntegerField(default=30)

    class Meta:
        verbose_name = "Política de comissão PAP"
        verbose_name_plural = "Políticas de comissão PAP"

    def __str__(self) -> str:
        return f"{self.canal} {self.vigencia}"

    @classmethod
    def vigente(cls) -> "PoliticaComissao":
        obj, _criado = cls.objects.get_or_create(pk=1)
        return obj


class DiaFiscal(models.Model):
    data = models.DateField(unique=True, db_index=True)
    peso_vl = models.FloatField(default=1.0)
    peso_gross = models.FloatField(default=1.0)
    feriado = models.BooleanField(default=False)
    observacao = models.CharField(max_length=100, blank=True)

    class Meta:
        ordering = ["data"]
        verbose_name = "Dia fiscal (DU)"
        verbose_name_plural = "Calendário de pesos DU"

    def __str__(self) -> str:
        return f"{self.data:%d/%m/%Y} VL {self.peso_vl} · Gross {self.peso_gross}"


class HistoricoOSAB(models.Model):
    data_processamento = models.DateTimeField(auto_now_add=True, db_index=True)
    parceiro = models.ForeignKey(
        "tickets.Parceiro",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="historicos_osab",
    )
    descricao_pdv = models.CharField(max_length=150)
    status = models.CharField(max_length=50, default="Ok")
    detalhes = models.JSONField(default=dict, blank=True)
    realizado_vl = models.FloatField(null=True, blank=True)
    atingimento_vl = models.FloatField(null=True, blank=True)
    realizado_gross = models.IntegerField(null=True, blank=True)
    atingimento_gross = models.FloatField(null=True, blank=True)
    comissao_total_projetada = models.FloatField(null=True, blank=True)
    mensagem = models.TextField(blank=True)

    class Meta:
        ordering = ["-data_processamento", "descricao_pdv"]
        verbose_name = "Histórico OSAB"
        verbose_name_plural = "Históricos OSAB"


class GrossMensal(models.Model):
    parceiro = models.ForeignKey(
        "tickets.Parceiro",
        on_delete=models.CASCADE,
        related_name="gross_mensal",
    )
    anomes = models.IntegerField()
    gross = models.IntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["parceiro", "anomes"],
                name="uniq_gross_parceiro_anomes",
            )
        ]
        verbose_name = "Gross mensal"
        verbose_name_plural = "Gross mensal"


class HistoricoChurn(models.Model):
    data_analise = models.DateField(db_index=True)
    parceiro = models.ForeignKey(
        "tickets.Parceiro",
        on_delete=models.CASCADE,
        related_name="historicos_churn",
    )
    pdv_nome = models.CharField(max_length=100)
    anomes_gross = models.IntegerField()
    gross = models.IntegerField()
    churn = models.IntegerField()
    taxa_churn = models.FloatField()
    churn_vol = models.IntegerField(
        default=0,
        help_text="Cancelamentos voluntários (TP_RETIRADA=VOL) na safra.",
    )
    taxa_churn_vol = models.FloatField(
        default=0,
        help_text="% VOL sobre o gross da safra (Churn M3 Vol / BKO).",
    )
    remanescentes = models.IntegerField()
    bonus_m10 = models.FloatField()
    mensagem = models.TextField(blank=True)
    detalhes = models.JSONField(
        default=list,
        blank=True,
        help_text="Linhas da base Excel do PDV (para anexo WhatsApp: VOL/não VOL, M3/M6 etc.).",
    )

    class Meta:
        ordering = ["pdv_nome", "-anomes_gross"]
        verbose_name = "Histórico de churn"
        verbose_name_plural = "Históricos de churn"


class RelatorioFPD(models.Model):
    class Indicador(models.TextChoices):
        FPD = "FPD", "FPD"
        SPD = "SPD", "SPD"
        TPD = "TPD", "TPD"

    class Segmento(models.TextChoices):
        TODOS = "todos", "Todos"
        VAREJO = "varejo", "Varejo"
        EMPRESARIAL = "empresarial", "Empresarial"

    lote = models.ForeignKey(
        LoteImportacao,
        on_delete=models.CASCADE,
        related_name="relatorios_fpd",
    )
    parceiro = models.ForeignKey(
        "tickets.Parceiro",
        on_delete=models.CASCADE,
        related_name="relatorios_fpd",
    )
    pdv_nome = models.CharField(max_length=150)
    indicador = models.CharField(
        max_length=8,
        choices=Indicador.choices,
        default=Indicador.FPD,
        db_index=True,
    )
    segmento = models.CharField(
        max_length=16,
        choices=Segmento.choices,
        default=Segmento.TODOS,
        db_index=True,
    )
    percentual = models.FloatField()
    total_faturas = models.IntegerField()
    total_abertas = models.IntegerField()
    mensagem = models.TextField(blank=True)
    detalhes = models.JSONField(default=dict, blank=True)
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-percentual", "pdv_nome"]
        verbose_name = "Relatório FPD"
        verbose_name_plural = "Relatórios FPD"
        indexes = [
            models.Index(fields=["parceiro", "indicador", "segmento"]),
        ]


class RelatorioFPDCidade(models.Model):
    lote = models.ForeignKey(
        LoteImportacao,
        on_delete=models.CASCADE,
        related_name="relatorios_fpd_cidade",
    )
    parceiro = models.ForeignKey(
        "tickets.Parceiro",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="relatorios_fpd_cidade",
    )
    cidade = models.CharField(max_length=150)
    mes = models.CharField(max_length=6, default="", db_index=True)
    indicador = models.CharField(
        max_length=8,
        choices=RelatorioFPD.Indicador.choices,
        default=RelatorioFPD.Indicador.FPD,
        db_index=True,
    )
    segmento = models.CharField(
        max_length=16,
        choices=RelatorioFPD.Segmento.choices,
        default=RelatorioFPD.Segmento.TODOS,
        db_index=True,
    )
    percentual = models.FloatField()
    total_faturas = models.IntegerField()
    total_abertas = models.IntegerField()
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-percentual", "cidade"]
        verbose_name = "Relatório FPD Cidade"
        verbose_name_plural = "Relatórios FPD Cidade"
        indexes = [
            models.Index(fields=["cidade", "mes", "indicador", "segmento"]),
        ]


class RelatorioComissionamento(models.Model):
    lote = models.ForeignKey(
        LoteImportacao,
        on_delete=models.CASCADE,
        related_name="relatorios_comissionamento",
    )
    parceiro = models.ForeignKey(
        "tickets.Parceiro",
        on_delete=models.CASCADE,
        related_name="relatorios_comissionamento",
    )
    pdv_nome = models.CharField(max_length=150)
    qtd_pedido = models.IntegerField(default=0)
    qtd_linha = models.IntegerField(default=0)
    total_pedido = models.FloatField(default=0)
    total_comissao = models.FloatField(default=0)
    mensagem = models.TextField(blank=True)
    arquivo = models.FileField(
        upload_to="gestao/comissionamento/%Y/%m/",
        blank=True,
    )
    detalhes = models.JSONField(default=dict, blank=True)
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-criado_em", "pdv_nome"]
        verbose_name = "Relatório de comissionamento"
        verbose_name_plural = "Relatórios de comissionamento"

    def __str__(self) -> str:
        return f"{self.pdv_nome} · {self.criado_em:%d/%m %H:%M}"


class RelatorioTarefa(models.Model):
    class TipoRelatorio(models.TextChoices):
        ABERTAS = "abertas", "Tarefas abertas (hoje)"
        FECHADAS = "fechadas", "Tarefas fechadas"
        FUTUROS = "futuros", "Agendamentos futuros"

    lote = models.ForeignKey(
        LoteImportacao,
        on_delete=models.CASCADE,
        related_name="relatorios_tarefa",
    )
    tipo_relatorio = models.CharField(max_length=20, choices=TipoRelatorio.choices, db_index=True)
    parceiro = models.ForeignKey(
        "tickets.Parceiro",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="relatorios_tarefa",
    )
    pdv_nome = models.CharField(max_length=150, blank=True)
    total = models.IntegerField(default=0)
    data_referencia = models.DateField()
    mensagem = models.TextField(blank=True)
    arquivo = models.FileField(upload_to="gestao/tarefas/%Y/%m/", blank=True)
    detalhes = models.JSONField(default=dict, blank=True)
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-criado_em", "pdv_nome"]
        verbose_name = "Relatório de tarefas"
        verbose_name_plural = "Relatórios de tarefas"

    def __str__(self) -> str:
        return f"{self.get_tipo_relatorio_display()} · {self.pdv_nome or 'MG'}"


class RelatorioVendaIndevida(models.Model):
    lote = models.ForeignKey(
        LoteImportacao,
        on_delete=models.CASCADE,
        related_name="relatorios_vi",
    )
    parceiro = models.ForeignKey(
        "tickets.Parceiro",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="relatorios_vi",
    )
    pdv_nome = models.CharField(max_length=150, blank=True)
    total = models.IntegerField(default=0)
    consolidado = models.BooleanField(default=False)
    data_referencia = models.DateField()
    mensagem = models.TextField(blank=True)
    arquivo = models.FileField(upload_to="gestao/venda_indevida/%Y/%m/", blank=True)
    detalhes = models.JSONField(default=dict, blank=True)
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-criado_em", "pdv_nome"]
        verbose_name = "Relatório de venda indevida"
        verbose_name_plural = "Relatórios de venda indevida"

    def __str__(self) -> str:
        if self.consolidado:
            return f"VI consolidado · {self.data_referencia}"
        return f"VI · {self.pdv_nome}"


class RelatorioRecompra(models.Model):
    lote = models.ForeignKey(
        LoteImportacao,
        on_delete=models.CASCADE,
        related_name="relatorios_recompra",
    )
    parceiro = models.ForeignKey(
        "tickets.Parceiro",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="relatorios_recompra",
    )
    pdv_nome = models.CharField(max_length=150, blank=True)
    total = models.IntegerField(default=0)
    consolidado = models.BooleanField(default=False)
    data_referencia = models.DateField()
    mensagem = models.TextField(blank=True)
    arquivo = models.FileField(upload_to="gestao/recompra/%Y/%m/", blank=True)
    detalhes = models.JSONField(default=dict, blank=True)
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-criado_em", "pdv_nome"]
        verbose_name = "Relatório de recompra"
        verbose_name_plural = "Relatórios de recompra"

    def __str__(self) -> str:
        if self.consolidado:
            return f"Recompra consolidado · {self.data_referencia}"
        return f"Recompra · {self.pdv_nome}"


class Destinatario(models.Model):
    class TipoDestino(models.TextChoices):
        INDIVIDUAL = "individual", "Número / contato"
        GRUPO = "grupo", "Grupo WhatsApp"

    parceiro = models.ForeignKey(
        "tickets.Parceiro",
        on_delete=models.CASCADE,
        related_name="destinatarios_gestao",
        null=True,
        blank=True,
    )
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="destinatarios_whatsapp",
        null=True,
        blank=True,
        db_index=True,
        help_text="Lista pessoal do especialista/gerência. Vazio = lista da gestão.",
    )
    nome = models.CharField("Nome do destino", max_length=150)
    jid = models.CharField(
        "JID WhatsApp",
        max_length=80,
        help_text="Número com DDI (ex.: 5531999999999) ou JID de grupo (…@g.us).",
    )
    tipo = models.CharField(
        max_length=20,
        choices=TipoDestino.choices,
        default=TipoDestino.INDIVIDUAL,
    )
    ativo = models.BooleanField(default=True)
    prioridade = models.PositiveIntegerField(default=100)
    envio_osab = models.BooleanField("OSAB", default=True)
    envio_capilaridade = models.BooleanField("Capilaridade", default=True)
    envio_fpd = models.BooleanField("FPD", default=True)
    envio_fpd_critico = models.BooleanField("FPD crítico (global)", default=False)
    envio_churn = models.BooleanField("Churn", default=True)
    envio_comissionamento = models.BooleanField("Comissionamento", default=False)
    envio_tarefas = models.BooleanField("Tarefas", default=False)
    envio_venda_indevida = models.BooleanField("Venda indevida", default=False)
    envio_recompra = models.BooleanField("Recompra", default=False)
    envio_resultados = models.BooleanField("Resultados", default=False)
    ranking_consolidado = models.BooleanField(
        "Grupo Consolidado / Resultados da Carteira",
        default=False,
        help_text="Marque se este for um grupo geral da carteira (sem PDV fixo). Ele ficará disponível no select de envio na tela de Resultados.",
    )
    razoes_sociais_comissionamento = models.TextField(
        "Razões sociais (comissionamento)",
        blank=True,
        help_text=(
            "Legado: razões extras além do cadastro em Parceiros. "
            "Prefira cadastrar a razão social na aba Parceiros."
        ),
    )
    email = models.EmailField(
        "E-mail",
        blank=True,
        help_text="Se preenchido e a máscara estiver marcada abaixo, o envio também vai por e-mail.",
    )
    email_osab = models.BooleanField("E-mail OSAB", default=False)
    email_capilaridade = models.BooleanField("E-mail Capilaridade", default=False)
    email_fpd = models.BooleanField("E-mail FPD", default=False)
    email_fpd_critico = models.BooleanField("E-mail FPD crítico", default=False)
    email_churn = models.BooleanField("E-mail Churn", default=False)
    email_comissionamento = models.BooleanField("E-mail Comissionamento", default=False)
    email_tarefas = models.BooleanField("E-mail Tarefas", default=False)
    email_venda_indevida = models.BooleanField("E-mail Venda indevida", default=False)
    email_recompra = models.BooleanField("E-mail Recompra", default=False)
    email_resultados = models.BooleanField("E-mail Resultados", default=False)
    criado_em = models.DateTimeField(auto_now_add=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["prioridade", "nome"]
        verbose_name = "Destinatário WhatsApp"
        verbose_name_plural = "Destinatários WhatsApp"

    def __str__(self) -> str:
        if self.parceiro_id and self.parceiro:
            return f"{self.nome} ({self.parceiro.nome})"
        return self.nome


class EnvioWhatsApp(models.Model):
    class Tipo(models.TextChoices):
        CAPILARIDADE = "capilaridade", "Capilaridade"
        OSAB = "osab", "OSAB"
        FPD = "fpd", "FPD"
        FPD_CRITICO = "fpd_critico", "FPD crítico"
        CHURN = "churn", "Churn"
        COMISSIONAMENTO = "comissionamento", "Comissionamento"
        TAREFAS = "tarefas", "Tarefas"
        VENDA_INDEVIDA = "venda_indevida", "Venda indevida"
        RECOMPRA = "recompra", "Recompra"
        PARCIAL = "parcial", "Parcial de vendas"
        ACUMULADO = "acumulado", "Acumulado do mês"
        RANKING = "ranking", "Ranking VB"
        RESUMO = "resumo", "Resumo geral"
        MASCARA = "mascara", "Máscara de atendimento"
        COMUNICADO = "comunicado", "Comunicado"
        CLIMA = "clima", "Clima operacional"
        LIVRE = "livre", "Mensagem livre"
        TESTE = "teste", "Teste WhatsApp"

    class Status(models.TextChoices):
        PENDENTE = "pendente", "Pendente"
        ENVIADO = "enviado", "Enviado"
        ERRO = "erro", "Erro"
        IGNORADO = "ignorado", "Ignorado"

    tipo = models.CharField(max_length=30, choices=Tipo.choices, db_index=True)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.PENDENTE, db_index=True
    )
    parceiro = models.ForeignKey(
        "tickets.Parceiro",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="envios_whatsapp",
    )
    destinatario = models.ForeignKey(
        Destinatario,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="envios",
    )
    destino_jid = models.CharField(max_length=80)
    destino_nome = models.CharField(max_length=150, blank=True)
    mensagem = models.TextField()
    modo_teste = models.BooleanField(default=False)
    syncwa_message_id = models.CharField(max_length=80, blank=True)
    syncwa_status = models.CharField(max_length=40, blank=True)
    erro = models.TextField(blank=True)
    criado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="envios_gestao",
    )
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-criado_em"]
        verbose_name = "Envio WhatsApp"
        verbose_name_plural = "Envios WhatsApp"

    def __str__(self) -> str:
        return f"{self.get_tipo_display()} → {self.destino_nome or self.destino_jid}"


class InstanciaWhatsApp(models.Model):
    """Sessão Evolution do especialista/gerência (QR no próprio celular)."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="instancia_whatsapp",
    )
    nome = models.CharField(max_length=80, unique=True)
    estado = models.CharField(max_length=40, blank=True)
    numero = models.CharField(max_length=40, blank=True)
    criado_em = models.DateTimeField(auto_now_add=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Instância WhatsApp"
        verbose_name_plural = "Instâncias WhatsApp"

    def __str__(self) -> str:
        return f"{self.nome} ({self.user})"

    def conectada(self) -> bool:
        return (self.estado or "").lower() in {"open", "connected", "online"}
