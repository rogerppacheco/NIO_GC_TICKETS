from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError

from tickets.tasks import _queryset_tickets_sem_descricao_limpa, backfill_revisao_descricoes


class Command(BaseCommand):
    help = (
        "Enfileira revisão Gemini (descricao_limpa) para tickets existentes "
        "que ainda não foram revisados."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--limit",
            type=int,
            default=None,
            help="Máximo de tickets a enfileirar (padrão: todos os pendentes).",
        )
        parser.add_argument(
            "--delay",
            type=float,
            default=15.0,
            help="Intervalo em segundos entre cada task (countdown). Padrão: 15 (free tier ~5/min).",
        )
        parser.add_argument(
            "--abertos",
            action="store_true",
            help="Restringe a tickets Novo / Em análise.",
        )
        parser.add_argument(
            "--novos",
            action="store_true",
            help="Restringe apenas a tickets com status Novo (sem tratamento).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Só conta pendentes; não enfileira nada.",
        )
        parser.add_argument(
            "--sync",
            action="store_true",
            help="Executa o orquestrador no processo atual (ainda enfileira as revisões no Celery).",
        )

    def handle(self, *args, **options):
        limit = options["limit"]
        if limit is not None and limit < 1:
            raise CommandError("--limit deve ser >= 1")

        delay = float(options["delay"])
        if delay < 0:
            raise CommandError("--delay não pode ser negativo")

        only_open = bool(options["abertos"])
        only_novo = bool(options["novos"])
        if only_open and only_novo:
            raise CommandError("Use --novos ou --abertos, não os dois.")
        dry_run = bool(options["dry_run"])
        pendentes = _queryset_tickets_sem_descricao_limpa(
            only_open=only_open, only_novo=only_novo
        ).count()
        self.stdout.write(f"Pendentes de revisão: {pendentes}")

        kwargs = {
            "limit": limit,
            "delay_seconds": delay,
            "only_open": only_open,
            "only_novo": only_novo,
            "dry_run": dry_run,
        }

        if dry_run or options["sync"]:
            resultado = backfill_revisao_descricoes.apply(kwargs=kwargs).get()
        else:
            async_result = backfill_revisao_descricoes.delay(**kwargs)
            self.stdout.write(f"Task enfileirada: {async_result.id}")
            self.stdout.write(
                self.style.SUCCESS(
                    "Orquestrador enviado ao Celery. Acompanhe os logs do worker."
                )
            )
            return

        if resultado.get("dry_run"):
            self.stdout.write(self.style.WARNING(f"Dry-run: {resultado}"))
            return

        self.stdout.write(
            self.style.SUCCESS(
                f"Enfileirados {resultado.get('enfileirados', 0)} ticket(s) "
                f"(delay={delay}s, only_novo={only_novo}, only_open={only_open})."
            )
        )
