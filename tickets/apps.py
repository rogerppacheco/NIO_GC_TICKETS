from django.apps import AppConfig


class TicketsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "tickets"

    def ready(self) -> None:
        # Registra signals de auditoria de arquivos e Zero-Touch Elite.
        from . import signals_arquivos  # noqa: F401
        from . import signals_elite  # noqa: F401
