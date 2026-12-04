# -*- coding: utf-8 -*-
"""Gera Excel do Plano de Operação simulado com histórico OSAB (últimos N meses)."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Count
from django.db.models.functions import TruncDate
from django.utils import timezone

from gestao.models import VendaOSAB
from tickets.acesso import ids_parceiros_da_gerencia
from tickets.models import CampanhaFormulario, PlanoOperacaoResposta
from tickets.plano_operacao_service import (
    SLUG_DEZ_2026,
    chave_data,
    exportar_excel,
)


def _media_arredondada(valores: list[float]) -> int:
    if not valores:
        return 0
    return max(0, int(round(sum(valores) / len(valores))))


def _historico_por_parceiro(parceiro_ids: list[int], inicio: date, fim: date) -> dict[int, dict]:
    """Retorna {parceiro_id: {dia_mes: {vendas: [...], vendedores: [...]}}}."""
    qs = (
        VendaOSAB.objects.filter(
            parceiro_id__in=parceiro_ids,
            data_abertura__date__gte=inicio,
            data_abertura__date__lte=fim,
        )
        .exclude(parceiro_id=None)
        .annotate(dia=TruncDate("data_abertura"))
        .values("parceiro_id", "dia")
        .annotate(
            vendas=Count("id"),
            vendedores=Count("matricula_vendedor", distinct=True),
        )
    )
    hist: dict[int, dict[int, dict[str, list[float]]]] = defaultdict(
        lambda: defaultdict(lambda: {"vendas": [], "vendedores": []})
    )
    for row in qs:
        dia = row["dia"]
        if not dia:
            continue
        pid = row["parceiro_id"]
        hist[pid][dia.day]["vendas"].append(float(row["vendas"] or 0))
        hist[pid][dia.day]["vendedores"].append(float(row["vendedores"] or 0))
    return hist


def montar_respostas_simuladas(
    campanha: CampanhaFormulario,
    *,
    gerencia: str = "PP",
    meses: int = 3,
) -> tuple[list[PlanoOperacaoResposta], dict]:
    hoje = timezone.localdate()
    fim = hoje - timedelta(days=1)
    # Aproxima N meses calendário.
    inicio = (fim.replace(day=1) - timedelta(days=32 * max(1, meses - 1))).replace(day=1)

    parceiros = list(
        ids_parceiros_da_gerencia(gerencia)
        .filter(ativo=True)
        .select_related("especialista")
        .order_by("nome")
    )
    if not parceiros:
        raise CommandError(f"Nenhum parceiro ativo encontrado para gerência {gerencia}.")

    hist = _historico_por_parceiro([p.id for p in parceiros], inicio, fim)
    datas = campanha.datas_operacao()
    respostas: list[PlanoOperacaoResposta] = []
    sem_hist = 0

    for p in parceiros:
        por_dia = hist.get(p.id) or {}
        if not por_dia:
            sem_hist += 1
        escala: dict[str, int] = {}
        metas: dict[str, int] = {}
        for d in datas:
            amostra = por_dia.get(d.day) or {"vendas": [], "vendedores": []}
            escala[chave_data(d)] = _media_arredondada(amostra["vendedores"])
            metas[chave_data(d)] = _media_arredondada(amostra["vendas"])

        total_vendas = sum(metas.values())
        total_vend = sum(escala.values())
        acoes_01_20 = [
            {
                "acao": "Simulação · aceleração (média histórica)",
                "mecanica": (
                    f"Escala/vendas baseadas na média do dia do mês "
                    f"em {inicio.strftime('%m/%Y')}–{fim.strftime('%m/%Y')} (OSAB)."
                ),
                "previsao_vendas": str(sum(metas[chave_data(d)] for d in campanha.datas_01_20())),
                "responsavel": (p.especialista.get_full_name() if p.especialista else "")
                or "Especialista",
            }
        ]
        acoes_21_31 = [
            {
                "acao": "Simulação · sustentação (média histórica)",
                "mecanica": (
                    f"Projeção 21–31 com a mesma lógica de média diária histórica OSAB."
                ),
                "previsao_vendas": str(sum(metas[chave_data(d)] for d in campanha.datas_21_31())),
                "responsavel": (p.especialista.get_full_name() if p.especialista else "")
                or "Especialista",
            }
        ]
        respostas.append(
            PlanoOperacaoResposta(
                campanha=campanha,
                parceiro=p,
                status=PlanoOperacaoResposta.Status.ENVIADO,
                escala_diaria=escala,
                metas_vb_du=metas,
                acoes_01_20=acoes_01_20,
                acoes_21_31=acoes_21_31,
                responsavel_nome=p.nome,
                responsavel_contato="",
                compromisso_confirmado=True,
                parecer_especialista=(
                    f"SIMULAÇÃO — histórico OSAB {inicio} a {fim}. "
                    f"Totais projetados no mês: {total_vend} vendedor-dia · {total_vendas} vendas."
                ),
            )
        )

    meta = {
        "parceiros": len(parceiros),
        "sem_historico": sem_hist,
        "inicio": inicio.isoformat(),
        "fim": fim.isoformat(),
        "gerencia": gerencia,
    }
    return respostas, meta


class Command(BaseCommand):
    help = (
        "Simula o Excel do Plano de Operação com médias diárias OSAB "
        "dos últimos meses para parceiros da gerência (padrão PP)."
    )

    def add_arguments(self, parser):
        parser.add_argument("--gerencia", default="PP")
        parser.add_argument("--meses", type=int, default=3)
        parser.add_argument(
            "--saida",
            default="",
            help="Caminho do .xlsx (padrão: /tmp/plano_operacao_simulado_PP.xlsx)",
        )
        parser.add_argument(
            "--stdout-b64",
            action="store_true",
            help="Imprime o arquivo em base64 (para download via SSH).",
        )

    def handle(self, *args, **options):
        campanha = CampanhaFormulario.objects.filter(slug=SLUG_DEZ_2026).first()
        if not campanha:
            raise CommandError(f"Campanha {SLUG_DEZ_2026} não encontrada.")

        respostas, meta = montar_respostas_simuladas(
            campanha,
            gerencia=options["gerencia"],
            meses=max(1, int(options["meses"] or 3)),
        )
        resp = exportar_excel(respostas, campanha)
        conteudo = resp.content

        saida = (options["saida"] or "").strip() or "/tmp/plano_operacao_simulado_PP.xlsx"
        path = Path(saida)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(conteudo)

        self.stdout.write(
            self.style.SUCCESS(
                f"Excel simulado: {path} ({len(conteudo)} bytes) · "
                f"{meta['parceiros']} PDVs · sem histórico: {meta['sem_historico']} · "
                f"janela {meta['inicio']} → {meta['fim']}"
            )
        )
        if options["stdout_b64"]:
            import base64

            self.stdout.write("BEGIN_B64")
            self.stdout.write(base64.b64encode(conteudo).decode("ascii"))
            self.stdout.write("END_B64")
