from __future__ import annotations

from django.core.management.base import BaseCommand
from django.utils import timezone

from tickets.models import StatusTicket, Ticket, tipos_sem_sync_osab


class Command(BaseCommand):
    help = (
        "Reabre (status Novo) tickets de tipos que não seguem a OSAB (ex.: reparo, mobilidade) "
        "e que o sincronismo marcou como Resolvido/Fechado sem ninguém tratar. "
        "Sem --aplicar apenas lista (simulação)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--aplicar",
            action="store_true",
            help="Grava a alteração. Sem esta opção é só simulação.",
        )
        parser.add_argument(
            "--tipo",
            action="append",
            default=[],
            help="Limita a um tipo (código). Pode repetir. Padrão: todos os tipos sem sincronismo OSAB.",
        )

    def handle(self, *args, **options):
        tipos = set(options["tipo"]) or tipos_sem_sync_osab()
        if not tipos:
            self.stdout.write("Nenhum tipo está com o sincronismo OSAB desligado.")
            return

        # Sem resposta salva = ninguém tratou: quem fechou foi o sincronismo da OSAB.
        base = Ticket.objects.filter(
            tipo__in=tipos,
            status__in=[StatusTicket.RESOLVIDO, StatusTicket.FECHADO],
        )
        suspeitos = base.filter(resposta_salva_em__isnull=True).select_related("parceiro")
        tratados = base.filter(resposta_salva_em__isnull=False).count()

        total = suspeitos.count()
        self.stdout.write(f"Tipos verificados: {', '.join(sorted(tipos))}")
        for t in suspeitos.order_by("criado_em")[:200]:
            self.stdout.write(
                f"  {t.protocolo} · {t.get_tipo_display()} · pedido {t.pedido or '—'} · "
                f"{t.parceiro.nome} · {t.get_status_display()}"
            )
        if total > 200:
            self.stdout.write(f"  … e mais {total - 200}")
        self.stdout.write(
            f"{total} ticket(s) fechado(s) sem tratamento. "
            f"{tratados} já tratado(s) por especialista foram mantidos."
        )

        if not options["aplicar"]:
            self.stdout.write(self.style.WARNING("Simulação: nada foi alterado. Use --aplicar para reabrir."))
            return

        agora = timezone.now()
        atualizados = Ticket.objects.filter(pk__in=list(suspeitos.values_list("pk", flat=True))).update(
            status=StatusTicket.NOVO,
            resolvido_em=None,
            atualizado_em=agora,
        )
        self.stdout.write(self.style.SUCCESS(f"{atualizados} ticket(s) reaberto(s) como Novo."))
