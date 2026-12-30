from django.contrib import admin

from .models import (
    Anexo,
    BkoAvaliacaoParceiro,
    BkoCompetencia,
    BlocoVertical,
    CampanhaFormulario,
    CheckinRotaDiaria,
    Comunicado,
    ComunicadoAnexo,
    ComunicadoLeitura,
    ContatoParceiro,
    Encaminhamento,
    Mascara,
    Mensagem,
    Parceiro,
    PlanoOperacaoResposta,
    ProblemaChamadoTI,
    ProblemaMobilidade,
    ParceiroPraca,
    CoberturaParceiro,
    PerfilStaff,
    PlanejamentoSemanalRota,
    ProcessoAnexo,
    ProcessoLink,
    ProcessoRepositorio,
    SolicitacaoVertical,
    Ticket,
    ConfigRespostaTipo,
)

admin.site.site_header = "NIO ESPECIALISTA Tickets"
admin.site.site_title = "NIO ESPECIALISTA Tickets"


class ContatoParceiroInline(admin.TabularInline):
    model = ContatoParceiro
    extra = 1


class ParceiroPracaInline(admin.TabularInline):
    model = ParceiroPraca
    extra = 1


@admin.register(Parceiro)
class ParceiroAdmin(admin.ModelAdmin):
    list_display = ("codigo_pdv", "nome", "razao_social", "especialista", "ativo", "bko_ativo")
    list_filter = ("ativo", "bko_ativo")
    search_fields = ("codigo_pdv", "nome", "razao_social")
    inlines = [ContatoParceiroInline, ParceiroPracaInline]

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        from gestao.destinatarios_especialista import sincronizar_destinatarios_especialistas

        sincronizar_destinatarios_especialistas(Parceiro.objects.filter(pk=obj.pk))


@admin.register(BkoCompetencia)
class BkoCompetenciaAdmin(admin.ModelAdmin):
    list_display = ("anomes", "status", "fechado_em", "fechado_por")
    list_filter = ("status",)


@admin.register(BkoAvaliacaoParceiro)
class BkoAvaliacaoParceiroAdmin(admin.ModelAdmin):
    list_display = (
        "parceiro",
        "competencia",
        "aderencia_pct",
        "faixa",
        "completo",
    )
    list_filter = ("faixa", "completo", "competencia")
    search_fields = ("parceiro__nome", "parceiro__codigo_pdv")


@admin.register(ContatoParceiro)
class ContatoParceiroAdmin(admin.ModelAdmin):
    list_display = ("nome", "parceiro", "telefone", "ativo")
    list_filter = ("ativo", "parceiro")
    search_fields = ("nome", "email", "telefone", "parceiro__codigo_pdv")


class MensagemInline(admin.TabularInline):
    model = Mensagem
    extra = 0


class AnexoInline(admin.TabularInline):
    model = Anexo
    extra = 0


@admin.register(Ticket)
class TicketAdmin(admin.ModelAdmin):
    list_display = (
        "protocolo",
        "parceiro",
        "contato",
        "tipo",
        "status",
        "resultado_status",
        "prioridade",
        "pedido",
        "tempo_retorno_tratamento",
        "criado_em",
    )
    list_filter = ("status", "tipo", "prioridade", "parceiro")
    search_fields = (
        "protocolo",
        "pedido",
        "documento_cliente",
        "descricao",
        "resultado_status",
        "resposta_publica",
        "contato__nome",
    )
    inlines = [MensagemInline, AnexoInline]
    readonly_fields = (
        "protocolo",
        "criado_em",
        "atualizado_em",
        "resposta_iniciada_em",
        "resposta_salva_em",
        "tempo_retorno_segundos",
    )


@admin.register(ProblemaMobilidade)
class ProblemaMobilidadeAdmin(admin.ModelAdmin):
    list_display = ("nome", "ordem", "ativo", "criado_por", "criado_em")
    list_filter = ("ativo",)
    search_fields = ("nome",)
    ordering = ("ordem", "nome")


@admin.register(ProblemaChamadoTI)
class ProblemaChamadoTIAdmin(admin.ModelAdmin):
    list_display = ("nome", "ordem", "ativo", "criado_por", "criado_em")
    list_filter = ("ativo",)
    search_fields = ("nome",)
    ordering = ("ordem", "nome")


@admin.register(Mascara)
class MascaraAdmin(admin.ModelAdmin):
    list_display = ("nome", "destino", "tipos", "enviar_email", "enviar_whatsapp", "ativo")
    list_filter = ("ativo", "enviar_email", "enviar_whatsapp")


@admin.register(Encaminhamento)
class EncaminhamentoAdmin(admin.ModelAdmin):
    list_display = ("ticket", "destino", "criado_em", "criado_por")
    search_fields = ("ticket__protocolo", "destino")


admin.site.register(Mensagem)
admin.site.register(Anexo)


@admin.register(PerfilStaff)
class PerfilStaffAdmin(admin.ModelAdmin):
    list_display = ("user", "papel", "fte", "gerencia", "tipo_destino_mascara", "whatsapp")
    list_filter = ("papel", "gerencia", "tipo_destino_mascara")


@admin.register(CoberturaParceiro)
class CoberturaParceiroAdmin(admin.ModelAdmin):
    list_display = ("perfil", "parceiro", "cobertura")
    list_select_related = ("perfil", "parceiro", "cobertura")


@admin.register(ConfigRespostaTipo)
class ConfigRespostaTipoAdmin(admin.ModelAdmin):
    list_display = ("tipo", "atualizado_em")
    search_fields = ("tipo",)


class ProcessoAnexoInline(admin.TabularInline):
    model = ProcessoAnexo
    extra = 0


class ProcessoLinkInline(admin.TabularInline):
    model = ProcessoLink
    extra = 0


@admin.register(ProcessoRepositorio)
class ProcessoRepositorioAdmin(admin.ModelAdmin):
    list_display = ("titulo", "categoria", "canal", "publico", "ativo", "ordem")
    list_filter = ("categoria", "canal", "publico", "ativo")
    search_fields = ("titulo", "slug", "tags", "finalidade")
    prepopulated_fields = {"slug": ("titulo",)}
    inlines = [ProcessoAnexoInline, ProcessoLinkInline]


@admin.register(ParceiroPraca)
class ParceiroPracaAdmin(admin.ModelAdmin):
    list_display = ("parceiro", "uf", "cidade", "bairro", "ativo")
    list_filter = ("uf", "ativo")
    search_fields = ("parceiro__codigo_pdv", "parceiro__nome", "cidade", "bairro")


@admin.register(CheckinRotaDiaria)
class CheckinRotaDiariaAdmin(admin.ModelAdmin):
    list_display = (
        "parceiro",
        "data",
        "tipo_rota",
        "qtd_vendedores",
        "mesma_rota",
        "dividir_bairros",
        "uf",
        "cidade",
        "bairro",
        "hp_livres",
    )
    list_filter = ("tipo_rota", "uf", "data")
    search_fields = ("parceiro__codigo_pdv", "parceiro__nome", "bairro", "cidade")
    date_hierarchy = "data"


@admin.register(PlanejamentoSemanalRota)
class PlanejamentoSemanalRotaAdmin(admin.ModelAdmin):
    list_display = (
        "parceiro",
        "semana_inicio",
        "vendas_planejadas",
        "meta_referencia",
        "status_alerta",
    )
    list_filter = ("status_alerta",)
    search_fields = ("parceiro__codigo_pdv", "parceiro__nome")
    date_hierarchy = "semana_inicio"


class BlocoVerticalInline(admin.TabularInline):
    model = BlocoVertical
    extra = 0


@admin.register(SolicitacaoVertical)
class SolicitacaoVerticalAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "nome_condominio",
        "cidade",
        "uf",
        "status",
        "total_hps",
        "criado_por",
        "contato",
        "data_criacao",
    )
    list_filter = ("status", "uf")
    search_fields = ("nome_condominio", "nome_sindico", "cep", "cidade")
    inlines = [BlocoVerticalInline]


class ComunicadoLeituraInline(admin.TabularInline):
    model = ComunicadoLeitura
    extra = 0
    raw_id_fields = ("usuario", "ticket")
    readonly_fields = ("lido_em",)


class ComunicadoAnexoInline(admin.TabularInline):
    model = ComunicadoAnexo
    extra = 0
    raw_id_fields = ("enviado_por",)
    readonly_fields = ("criado_em",)


@admin.register(Comunicado)
class ComunicadoAdmin(admin.ModelAdmin):
    list_display = ("titulo", "publico", "ativo", "publicado_em", "criado_por")
    list_filter = ("ativo", "publico")
    search_fields = ("titulo", "corpo")
    inlines = [ComunicadoAnexoInline, ComunicadoLeituraInline]


@admin.register(ComunicadoLeitura)
class ComunicadoLeituraAdmin(admin.ModelAdmin):
    list_display = ("comunicado", "usuario", "entendeu", "ticket", "lido_em")
    list_filter = ("entendeu",)
    search_fields = ("comunicado__titulo", "usuario__username")
    raw_id_fields = ("comunicado", "usuario", "ticket")


@admin.register(CampanhaFormulario)
class CampanhaFormularioAdmin(admin.ModelAdmin):
    list_display = ("titulo", "slug", "ativo", "ano", "data_inicio", "data_fim")
    list_filter = ("ativo", "ano")
    search_fields = ("titulo", "slug")
    prepopulated_fields = {"slug": ("titulo",)}


@admin.register(PlanoOperacaoResposta)
class PlanoOperacaoRespostaAdmin(admin.ModelAdmin):
    list_display = ("parceiro", "campanha", "status", "enviado_em", "atualizado_em")
    list_filter = ("status", "campanha")
    search_fields = ("parceiro__codigo_pdv", "parceiro__nome", "responsavel_nome")
    raw_id_fields = ("parceiro", "contato", "preenchido_por", "revisado_por", "campanha")

