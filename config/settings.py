import os
from pathlib import Path

import dj_database_url
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = os.environ.get("SECRET_KEY", "dev-only-change-me-nio-gc-tickets")
DEBUG = os.environ.get("DEBUG", "True").lower() in {"1", "true", "yes", "on"}
ALLOWED_HOSTS = [h.strip() for h in os.environ.get("ALLOWED_HOSTS", "*").split(",") if h.strip()]
CSRF_TRUSTED_ORIGINS = [
    o.strip()
    for o in os.environ.get("CSRF_TRUSTED_ORIGINS", "").split(",")
    if o.strip()
]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "tickets.apps.TicketsConfig",
    "gestao",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "gestao.middleware.RequestContextMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "tickets.middleware.AcessoInternoMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "tickets.context_processors.nav_counts",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

DATABASE_URL = os.environ.get("DATABASE_URL", f"sqlite:///{BASE_DIR / 'db.sqlite3'}")
DATABASES = {
    "default": dj_database_url.parse(
        DATABASE_URL,
        conn_max_age=600,
        conn_health_checks=True,
    )
}

POSTGRES_SCHEMA = os.environ.get("POSTGRES_SCHEMA", "nio_gc_tickets").strip()
if DATABASES["default"].get("ENGINE", "").endswith("postgresql"):
    options = DATABASES["default"].setdefault("OPTIONS", {})
    # Schema do app primeiro: auth_user local (não o cadastro da viabilidade em public).
    options["options"] = f"-c search_path={POSTGRES_SCHEMA},public"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 10},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "pt-br"
TIME_ZONE = "America/Sao_Paulo"
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]

# --- Media / anexos ---
# Local (dev): disco do projeto
# Produção: Cloudflare R2 (S3-compatível) quando as variáveis R2_* estiverem setadas
MEDIA_URL = "/media/"
MEDIA_ROOT = Path(os.environ.get("MEDIA_ROOT", BASE_DIR / "media"))

TRADEHUB_DIR = Path(os.environ.get("TRADEHUB_DIR", BASE_DIR / "tradehub"))
TRADEHUB_R2_PREFIX = os.environ.get("TRADEHUB_R2_PREFIX", "tradehub/").strip() or "tradehub/"
if not TRADEHUB_R2_PREFIX.endswith("/"):
    TRADEHUB_R2_PREFIX += "/"

def _normalize_s3_public_domain(raw: str) -> str:
    """Host público sem scheme/barra — ex.: arquivos.nioprojetos.com.br."""
    host = (raw or "").strip()
    host = host.replace("https://", "").replace("http://", "").split("/")[0]
    return host.rstrip(".")


R2_ACCOUNT_ID = os.environ.get("R2_ACCOUNT_ID", "").strip()
R2_ACCESS_KEY_ID = os.environ.get("R2_ACCESS_KEY_ID", "").strip()
R2_SECRET_ACCESS_KEY = os.environ.get("R2_SECRET_ACCESS_KEY", "").strip()
R2_BUCKET_NAME = os.environ.get("R2_BUCKET_NAME", "").strip()
# Domínio custom do R2 (preferir). Alias S3_CUSTOM_DOMAIN = mesmo valor.
R2_CUSTOM_DOMAIN = _normalize_s3_public_domain(
    os.environ.get("R2_CUSTOM_DOMAIN")
    or os.environ.get("S3_CUSTOM_DOMAIN")
    or ""
)
# Legado: URL pública .r2.dev — firewalls corporativos costumam bloquear.
R2_PUBLIC_BASE_URL = os.environ.get("R2_PUBLIC_BASE_URL", "").strip()

USE_R2 = all([R2_ACCOUNT_ID, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY, R2_BUCKET_NAME])

if USE_R2:
    AWS_ACCESS_KEY_ID = R2_ACCESS_KEY_ID
    AWS_SECRET_ACCESS_KEY = R2_SECRET_ACCESS_KEY
    AWS_STORAGE_BUCKET_NAME = R2_BUCKET_NAME
    # API S3 (upload/delete) continua no endpoint Cloudflare — NÃO é a URL pública.
    AWS_S3_ENDPOINT_URL = f"https://{R2_ACCOUNT_ID}.r2.cloudflarestorage.com"
    AWS_S3_REGION_NAME = "auto"
    AWS_DEFAULT_ACL = None
    AWS_QUERYSTRING_AUTH = False
    AWS_S3_FILE_OVERWRITE = False
    AWS_S3_OBJECT_PARAMETERS = {"CacheControl": "public, max-age=86400"}
    AWS_S3_SIGNATURE_VERSION = "s3v4"
    AWS_S3_ADDRESSING_STYLE = "path"
    AWS_S3_URL_PROTOCOL = "https:"
    AWS_S3_USE_SSL = True

    if R2_CUSTOM_DOMAIN:
        # URLs geradas: https://arquivos.nioprojetos.com.br/anexos/...
        AWS_S3_CUSTOM_DOMAIN = R2_CUSTOM_DOMAIN
        MEDIA_URL = f"https://{R2_CUSTOM_DOMAIN}/"
    elif R2_PUBLIC_BASE_URL:
        # Fallback legado (.r2.dev) — migrar para R2_CUSTOM_DOMAIN / S3_CUSTOM_DOMAIN.
        base = R2_PUBLIC_BASE_URL.rstrip("/")
        AWS_S3_CUSTOM_DOMAIN = _normalize_s3_public_domain(base)
        MEDIA_URL = f"https://{AWS_S3_CUSTOM_DOMAIN}/"
    else:
        # Sem domínio público: URLs assinadas via endpoint S3.
        AWS_S3_CUSTOM_DOMAIN = None
        MEDIA_URL = f"{AWS_S3_ENDPOINT_URL}/{R2_BUCKET_NAME}/"
        AWS_QUERYSTRING_AUTH = True

    STORAGES = {
        "default": {"BACKEND": "storages.backends.s3boto3.S3Boto3Storage"},
        "staticfiles": {
            "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"
        },
    }
else:
    STORAGES = {
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {
            "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"
        },
    }

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# --- Cache (Redis em produção; LocMem local/testes) ---
REDIS_URL = (
    os.environ.get("REDIS_URL")
    or os.environ.get("REDIS_PRIVATE_URL")
    or os.environ.get("REDISCLOUD_URL")
    or ""
).strip()

_VTOP_CACHE = {
    "BACKEND": "django.core.cache.backends.db.DatabaseCache",
    "LOCATION": "vtop_cache",
}

if REDIS_URL:
    CACHES = {
        "default": {
            "BACKEND": "django_redis.cache.RedisCache",
            "LOCATION": REDIS_URL,
            "OPTIONS": {
                "CLIENT_CLASS": "django_redis.client.DefaultClient",
                # Não derruba a app se o Redis oscilar (Railway cold start, failover).
                "IGNORE_EXCEPTIONS": True,
            },
            "KEY_PREFIX": "nio",
            "TIMEOUT": 300,
        },
        "vtop": _VTOP_CACHE,
    }
else:
    CACHES = {
        "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"},
        "vtop": _VTOP_CACHE,
    }

# KPIs do dashboard (Count/Avg sobre milhares de tickets)
DASHBOARD_CACHE_TTL = int(os.environ.get("DASHBOARD_CACHE_TTL", "300") or "300")  # 5 min

# Rate limiting (django-ratelimit) — desliga em manage.py test
import sys

TESTING = (
    "test" in sys.argv
    or any("pytest" in (a or "") for a in sys.argv)
    or os.environ.get("TESTING", "").lower() in {"1", "true", "yes"}
)
# Live server / E2E: ManifestStaticFilesStorage exige collectstatic; em testes usamos storage simples.
if TESTING:
    STORAGES = {
        **STORAGES,
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
        },
    }
RATELIMIT_ENABLE = (not TESTING) and os.environ.get("RATELIMIT_ENABLE", "true").lower() in {
    "1",
    "true",
    "yes",
    "on",
}
RATELIMIT_USE_CACHE = "default"
RATELIMIT_VIEW = "tickets.views.ratelimit_excedido"

# --- Celery (broker = Redis; eager sem REDIS_URL / em testes) ---
_CELERY_EAGER = TESTING or not bool(REDIS_URL)
CELERY_BROKER_URL = REDIS_URL if REDIS_URL else "memory://"
CELERY_RESULT_BACKEND = REDIS_URL if REDIS_URL else None
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"
CELERY_TIMEZONE = "America/Sao_Paulo"
CELERY_ENABLE_UTC = True
CELERY_TASK_TRACK_STARTED = True
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
CELERY_TASK_ACKS_LATE = True
CELERY_TASK_ALWAYS_EAGER = _CELERY_EAGER
CELERY_TASK_EAGER_PROPAGATES = True
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True
# Em modo eager não precisa conectar no broker (evita warning de hostname).
CELERY_BROKER_URL = CELERY_BROKER_URL if not _CELERY_EAGER else "memory://"
# Beat schedule também em config/celery.py (fonte canônica ao subir o processo beat).
CELERY_BEAT_SCHEDULE = {
    "monitorar-slas-tickets-a-cada-5-min": {
        "task": "tickets.monitorar_slas_tickets",
        "schedule": 300.0,
        "options": {"expires": 240},
    },
}

# --- Sentry (erros 500 + performance tracing) ---
SENTRY_DSN = (os.environ.get("SENTRY_DSN") or "").strip()
SENTRY_TRACES_SAMPLE_RATE = float(os.environ.get("SENTRY_TRACES_SAMPLE_RATE", "0.1") or "0.1")
if SENTRY_DSN and not TESTING:
    import sentry_sdk
    from sentry_sdk.integrations.celery import CeleryIntegration
    from sentry_sdk.integrations.django import DjangoIntegration
    from sentry_sdk.integrations.redis import RedisIntegration

    sentry_sdk.init(
        dsn=SENTRY_DSN,
        integrations=[
            DjangoIntegration(),
            CeleryIntegration(),
            RedisIntegration(),
        ],
        traces_sample_rate=max(0.0, min(1.0, SENTRY_TRACES_SAMPLE_RATE)),
        environment=(
            os.environ.get("SENTRY_ENVIRONMENT")
            or os.environ.get("RAILWAY_ENVIRONMENT_NAME")
            or ("development" if DEBUG else "production")
        ),
        release=os.environ.get("RAILWAY_GIT_COMMIT_SHA") or None,
    )

# --- SmartRiser / V.top (Projeto Vertical) ---
# Sessão OAuth V.tal persistida (NÃO apagar entre testes — evita relogar o IdP corporativo).
VTOP_STORAGE_STATE = os.environ.get(
    "VTOP_STORAGE_STATE", str(BASE_DIR / ".playwright_vtop_state.json")
)
# Railway (disco efêmero): JSON do storage_state em base64 gerado no PC.
VTOP_STORAGE_STATE_B64 = os.environ.get("VTOP_STORAGE_STATE_B64", "").strip()
# Local: False para ver o browser. Produção: True (login via QR Code exibido na tela).
VTOP_HEADLESS = os.environ.get("VTOP_HEADLESS", "False").lower() in {"1", "true", "yes"}
# Emergência: True bloqueia QUALQUER criação de obra (só reabre obra existente).
VTOP_BLOQUEAR_CRIAR_OBRA = os.environ.get("VTOP_BLOQUEAR_CRIAR_OBRA", "False").lower() in {
    "1",
    "true",
    "yes",
}
VTOP_PERMITIR_CRIAR_OBRA = os.environ.get("VTOP_PERMITIR_CRIAR_OBRA", "True").lower() in {
    "1",
    "true",
    "yes",
}
# False: falha de anexo NÃO aborta o fluxo (salva/valida mesmo assim).
VTOP_ANEXO_OBRIGATORIO = os.environ.get("VTOP_ANEXO_OBRIGATORIO", "False").lower() in {
    "1",
    "true",
    "yes",
}

LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "fila"
LOGOUT_REDIRECT_URL = "login"

SESSION_COOKIE_AGE = 8 * 3600
SESSION_EXPIRE_AT_BROWSER_CLOSE = True
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"

SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG

# --- Consultas DFV/CDOE (Power BI ao vivo — mesmo serviço do site-record) ---
DFV_POWERBI_ENABLED = os.environ.get("DFV_POWERBI_ENABLED", "true").lower() in {
    "1",
    "true",
    "yes",
    "on",
    "sim",
}
DFV_POWERBI_RESOURCE_KEY = os.environ.get(
    "DFV_POWERBI_RESOURCE_KEY", "8a9db8f9-7cf1-4db5-90d2-5259ad149eba"
).strip()
DFV_POWERBI_CLUSTER = os.environ.get(
    "DFV_POWERBI_CLUSTER", "https://wabi-brazil-south-b-primary-api.analysis.windows.net"
).strip()
DFV_POWERBI_MODEL_ID = int(os.environ.get("DFV_POWERBI_MODEL_ID", "6061538") or "6061538")
DFV_POWERBI_SP_RESOURCE_KEY = os.environ.get(
    "DFV_POWERBI_SP_RESOURCE_KEY", "81e95c1a-e770-44e3-9646-19df8443756c"
).strip()
DFV_POWERBI_SP_MODEL_ID = int(os.environ.get("DFV_POWERBI_SP_MODEL_ID", "7340452") or "7340452")
DFV_POWERBI_SUL_RESOURCE_KEY = os.environ.get(
    "DFV_POWERBI_SUL_RESOURCE_KEY", "cc212c25-1b6a-4301-877b-703e2c7aa788"
).strip()
DFV_POWERBI_SUL_MODEL_ID = int(os.environ.get("DFV_POWERBI_SUL_MODEL_ID", "6062850") or "6062850")
DFV_POWERBI_CO_RESOURCE_KEY = os.environ.get(
    "DFV_POWERBI_CO_RESOURCE_KEY", "a321b404-8186-4645-8070-507a8fea6abb"
).strip()
DFV_POWERBI_CO_MODEL_ID = int(os.environ.get("DFV_POWERBI_CO_MODEL_ID", "6063900") or "6063900")
DFV_POWERBI_NNE_RESOURCE_KEY = os.environ.get(
    "DFV_POWERBI_NNE_RESOURCE_KEY", "7b6cd391-63ef-4af2-9b09-1b0b1caa29a9"
).strip()
DFV_POWERBI_NNE_MODEL_ID = int(os.environ.get("DFV_POWERBI_NNE_MODEL_ID", "6064171") or "6064171")
DFV_POWERBI_TIMEOUT_SECONDS = float(os.environ.get("DFV_POWERBI_TIMEOUT_SECONDS", "18") or "18")
DFV_POWERBI_CACHE_TTL_SECONDS = int(os.environ.get("DFV_POWERBI_CACHE_TTL_SECONDS", "600") or "600")

# Formulário Google Forms do projeto consulta-viabilidade-vtal (mesmo link da tela de login)
VIABILIDADE_FORMS_URL = os.environ.get(
    "VIABILIDADE_FORMS_URL",
    "https://docs.google.com/forms/d/e/1FAIpQLScnXtSMB3EMutB88IfAg3ihGxUj60nAM6BZqmt4m24TsyPoAw/viewform",
).strip()

# --- Google Gemini (revisão de descrição dos tickets) ---
GEMINI_API_KEY = (os.environ.get("GEMINI_API_KEY") or "").strip()
GEMINI_MODEL = (os.environ.get("GEMINI_MODEL") or "gemini-flash-latest").strip() or "gemini-flash-latest"

# --- WhatsApp: Evolution API + n8n (mesmo padrão do site-record) ---
EVOLUTION_API_URL = os.environ.get("EVOLUTION_API_URL", "").strip()
EVOLUTION_API_KEY = os.environ.get("EVOLUTION_API_KEY", "").strip()
EVOLUTION_INSTANCE_NAME = os.environ.get("EVOLUTION_INSTANCE_NAME", "nio_gc_tickets").strip() or "nio_gc_tickets"
N8N_OUTBOUND_WEBHOOK_URL = (
    os.environ.get("N8N_OUTBOUND_WEBHOOK_URL") or os.environ.get("N8N_WEBHOOK_URL") or ""
).strip()
N8N_WEBHOOK_URL = os.environ.get("N8N_WEBHOOK_URL", "").strip()

# --- Fase 6: Zero-Touch Elite / Telegram (Portal Sir via n8n) ---
# Off por padrão: sem bot/Telegram conectado, Elite nasce como Novo (manual).
ELITE_ZERO_TOUCH_ENABLED = (
    os.environ.get("ELITE_ZERO_TOUCH_ENABLED") or "False"
).lower() in {"1", "true", "yes", "on"}
# Token bidirecional (NIO ↔ n8n). Header: X-Nio-Token
NIO_INTERNAL_TOKEN = (os.environ.get("NIO_INTERNAL_TOKEN") or "").strip()
# Webhook de ENTRADA no n8n para acionar o bot (separado do outbound WhatsApp).
N8N_ELITE_WEBHOOK_URL = (
    os.environ.get("N8N_ELITE_WEBHOOK_URL")
    or os.environ.get("N8N_TELEGRAM_WEBHOOK_URL")
    or ""
).strip()
N8N_ELITE_TIMEOUT = int(os.environ.get("N8N_ELITE_TIMEOUT", "30") or "30")
WHATSAPP_TEST_JID = (os.environ.get("WHATSAPP_TEST_JID") or os.environ.get("SYNCWA_TEST_JID") or "").strip()
SYNCWA_TEST_JID = WHATSAPP_TEST_JID
SYNCWA_MODO_TESTE = (
    os.environ.get("WHATSAPP_MODO_TESTE") or os.environ.get("SYNCWA_MODO_TESTE") or "False"
).lower() in {"1", "true", "yes", "on"}
SYNCWA_TIMEOUT = int(os.environ.get("SYNCWA_TIMEOUT", "60"))
# Retry só em rate-limit Evolution/WhatsApp (rate-overlimit / HTTP 429 / 400 típicos).
SYNCWA_RATE_LIMIT_RETRIES = int(os.environ.get("SYNCWA_RATE_LIMIT_RETRIES", "3"))
SYNCWA_RATE_LIMIT_BACKOFF_SEG = float(os.environ.get("SYNCWA_RATE_LIMIT_BACKOFF_SEG", "2"))
# Pausa entre PDVs no lote Capilaridade (todos) para não disparar motivacionais em rajada.
CAPILARIDADE_LOTE_DELAY_SEG = float(os.environ.get("CAPILARIDADE_LOTE_DELAY_SEG", "2.5"))
FPD_PERCENTUAL_CRITICO = float(os.environ.get("FPD_PERCENTUAL_CRITICO", "30"))

# SMTP — mesmo padrão do sistema de auditorias (Office 365 / sysr)
SMTP_HOST = (os.environ.get("SMTP_HOST") or "").strip()
SMTP_PORT = int(os.environ.get("SMTP_PORT", "587") or "587")
SMTP_USER = (os.environ.get("SMTP_USER") or "").strip()
SMTP_PASS = os.environ.get("SMTP_PASS") or ""
SMTP_FROM = (os.environ.get("SMTP_FROM") or "").strip()
SMTP_USE_TLS = (os.environ.get("SMTP_USE_TLS", "true") or "true").strip().lower() in {
    "1",
    "true",
    "yes",
    "on",
    "sim",
}

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "verbose": {
            "format": "[{asctime}] {levelname} {name}: {message}",
            "style": "{",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "verbose",
        },
    },
    "root": {
        "handlers": ["console"],
        "level": "INFO",
    },
    "loggers": {
        "django": {
            "handlers": ["console"],
            "level": "INFO",
            "propagate": False,
        },
        "django.request": {
            "handlers": ["console"],
            "level": "ERROR",
            "propagate": False,
        },
    },
}
