from django.apps import AppConfig


class TicketsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "tickets"

    def ready(self) -> None:
        # Registra signals de auditoria de arquivos.
        from . import signals_arquivos  # noqa: F401
