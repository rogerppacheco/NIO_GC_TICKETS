from __future__ import annotations

from django.core.management.base import BaseCommand

from gestao.models import ConfiguracaoOSAB
from gestao.periodo import hoje
from gestao.pipelines.calendario import defaults_osab
from gestao.pipelines.osab import (
    CONVERSAO_VL_GROSS_PLANO_OPERACAO,
    calcular_osab,
    metas_plano_operacao_por_parceiro,
)
from tickets.models import Parceiro


class Command(BaseCommand):
    help = (
        "Preenche ConfiguracaoOSAB (Meta VL e Meta Gross = 75% VL) para PDVs sem meta "
        "cadastrada no mês usando o Plano de Operação, e recalcula o relatório OSAB."
    )

    def add_arguments(self, parser):
        ref = hoje()
        parser.add_argument("--ano", type=int, default=ref.year)
        parser.add_argument("--mes", type=int, default=ref.month)
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Apenas mostra os PDVs que seriam preenchidos, sem gravar.",
        )
        parser.add_argument(
            "--sem-recalcular",
            action="store_true",
            help="Não recalcula os relatórios OSAB após gravar as metas.",
        )

    def handle(self, *args, **options):
        ano = int(options["ano"])
        mes = int(options["mes"])
        dry_run = bool(options["dry_run"])
        sem_recalcular = bool(options["sem_recalcular"])

        planos = metas_plano_operacao_por_parceiro(ano, mes)
        if not planos:
            self.stdout.write(
                self.style.WARNING(
                    f"Nenhum Plano de Operação preenchido encontrado para {mes:02d}/{ano}."
                )
            )
            return

        existentes = set(
            ConfiguracaoOSAB.objects.filter(ano=ano, mes=mes)
            .exclude(meta_vl=0, meta_gross=0)
            .values_list("parceiro_id", flat=True)
        )
        faltantes = {pid: vl for pid, vl in planos.items() if pid not in existentes}
        if not faltantes:
            self.stdout.write(
                self.style.SUCCESS(
                    f"Todos os PDVs com Plano de Operação em {mes:02d}/{ano} já possuem meta OSAB."
                )
            )
            return

        parceiros = {
            p.id: p for p in Parceiro.objects.filter(id__in=faltantes.keys()).order_by("nome")
        }
        du_defaults = defaults_osab(ano, mes)
        criados: list[Parceiro] = []

        for pid, meta_vl in sorted(
            faltantes.items(), key=lambda kv: parceiros.get(kv[0]).nome if kv[0] in parceiros else ""
        ):
            parceiro = parceiros.get(pid)
            if not parceiro:
                continue
            meta_gross = round(meta_vl * CONVERSAO_VL_GROSS_PLANO_OPERACAO)
            self.stdout.write(
                f"  - {parceiro.nome}: Meta VL={meta_vl} | Meta Gross={meta_gross} (75%)"
            )
            if dry_run:
                continue
            defaults = {
                "meta_vl": meta_vl,
                "meta_gross": meta_gross,
                **du_defaults,
            }
            ConfiguracaoOSAB.objects.update_or_create(
                parceiro=parceiro,
                ano=ano,
                mes=mes,
                defaults=defaults,
            )
            criados.append(parceiro)

        if dry_run:
            self.stdout.write(
                self.style.WARNING(f"[dry-run] {len(faltantes)} PDV(s) seriam preenchidos.")
            )
            return

        self.stdout.write(
            self.style.SUCCESS(
                f"{len(criados)} ConfiguracaoOSAB preenchida(s) para {mes:02d}/{ano}."
            )
        )
        if criados and not sem_recalcular:
            res = calcular_osab(ano, mes, parceiros=criados)
            self.stdout.write(
                self.style.SUCCESS(
                    f"Relatórios OSAB recalculados: {res.get('pdvs', 0)} PDV(s)."
                )
            )
