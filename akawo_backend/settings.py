import os
from pathlib import Path
BASE_DIR = Path(__file__).resolve().parent.parent
SECRET_KEY = os.environ.get("SECRET_KEY", "dev-only-change-me-in-production")
# Local runserver defaults to DEBUG on (so static files serve without collectstatic);
# on Render (RENDER env present) it defaults off. DEBUG env var always wins.
DEBUG = os.environ.get("DEBUG", "0" if os.environ.get("RENDER") else "1") == "1"
# Render 400 fix (v12): a manually-set ALLOWED_HOSTS / CSRF_TRUSTED_ORIGINS
# env var in the Render dashboard used to REPLACE these defaults entirely,
# so the live host (akawox.onrender.com) was rejected with HTTP 400
# (DisallowedHost) even though the deploy itself succeeded. Env values now
# only ADD hosts/origins: localhost, every *.onrender.com subdomain, and
# Render's own RENDER_EXTERNAL_HOSTNAME are always allowed. Entries are
# stripped of spaces and any scheme/path a dashboard paste may include.
def _env_hosts(name):
    hosts = []
    for raw in os.environ.get(name, "").split(","):
        host = raw.strip().lower()
        for scheme in ("https://", "http://"):
            if host.startswith(scheme):
                host = host[len(scheme):]
        host = host.split("/")[0].strip()
        if host and host not in hosts:
            hosts.append(host)
    return hosts

ALLOWED_HOSTS = _env_hosts("ALLOWED_HOSTS")
for _host in ("localhost", "127.0.0.1", ".onrender.com",
              os.environ.get("RENDER_EXTERNAL_HOSTNAME", "").strip().lower()):
    if _host and _host not in ALLOWED_HOSTS:
        ALLOWED_HOSTS.append(_host)

def _env_origins(name):
    origins = []
    for raw in os.environ.get(name, "").split(","):
        origin = raw.strip().rstrip("/")
        if origin and "://" not in origin:
            origin = "https://" + origin
        if origin and origin not in origins:
            origins.append(origin)
    return origins

CSRF_TRUSTED_ORIGINS = _env_origins("CSRF_TRUSTED_ORIGINS")
for _origin in ("https://*.onrender.com",):
    if _origin not in CSRF_TRUSTED_ORIGINS:
        CSRF_TRUSTED_ORIGINS.append(_origin)
_render_host = os.environ.get("RENDER_EXTERNAL_HOSTNAME", "").strip().lower()
if _render_host and f"https://{_render_host}" not in CSRF_TRUSTED_ORIGINS:
    CSRF_TRUSTED_ORIGINS.append(f"https://{_render_host}")
INSTALLED_APPS = ["django.contrib.admin","django.contrib.auth","django.contrib.contenttypes","django.contrib.sessions","django.contrib.messages","django.contrib.staticfiles","core"]
MIDDLEWARE = ["django.middleware.gzip.GZipMiddleware","django.middleware.security.SecurityMiddleware","whitenoise.middleware.WhiteNoiseMiddleware","django.contrib.sessions.middleware.SessionMiddleware","django.middleware.common.CommonMiddleware","django.middleware.csrf.CsrfViewMiddleware","django.contrib.auth.middleware.AuthenticationMiddleware","django.contrib.messages.middleware.MessageMiddleware","django.middleware.clickjacking.XFrameOptionsMiddleware"]
ROOT_URLCONF = "akawo_backend.urls"
# Production: cached template loader (templates compiled once, not per request).
# Local DEBUG keeps the reloading loaders so edits show without a restart.
_TEMPLATE_LOADERS = [] if DEBUG else [("django.template.loaders.cached.Loader",
    ["django.template.loaders.filesystem.Loader",
     "django.template.loaders.app_directories.Loader"])]
TEMPLATES = [{"BACKEND": "django.template.backends.django.DjangoTemplates",
              "DIRS": [BASE_DIR / "templates"], "APP_DIRS": DEBUG,
              "OPTIONS": ({"loaders": _TEMPLATE_LOADERS} if _TEMPLATE_LOADERS else {}) | {
                  "context_processors": [
                      "django.template.context_processors.request",
                      "django.contrib.auth.context_processors.auth",
                      "django.contrib.messages.context_processors.messages",
                      "core.context_processors.paystack"]}}]
WSGI_APPLICATION = "akawo_backend.wsgi.application"
if os.environ.get("DATABASE_URL"):
    import dj_database_url
    DATABASES = {"default": dj_database_url.config(conn_max_age=600, ssl_require=True)}
else:
    DATABASES = {"default":{"ENGINE":"django.db.backends.sqlite3","NAME":BASE_DIR/"db.sqlite3"}}
AUTH_PASSWORD_VALIDATORS = [{"NAME":"django.contrib.auth.password_validation.MinimumLengthValidator","OPTIONS":{"min_length":8}}]
LANGUAGE_CODE="en-us"; TIME_ZONE="Africa/Lagos"; USE_I18N=True; USE_TZ=True
STATIC_URL="/static/"; STATICFILES_DIRS=[BASE_DIR/"static"]; STATIC_ROOT=BASE_DIR/"staticfiles"
# WhiteNoise serves collected files on Render; in DEBUG it also uses finders so
# local runserver works before collectstatic has ever been run.
WHITENOISE_USE_FINDERS=DEBUG
# CSS/JS URLs are versioned (?v=...), so browsers may cache them for a year;
# a new release bumps the version and busts the cache instantly.
WHITENOISE_MAX_AGE=31536000
STORAGES={"default":{"BACKEND":"django.core.files.storage.FileSystemStorage"},"staticfiles":{"BACKEND":"whitenoise.storage.CompressedStaticFilesStorage"}}
MEDIA_URL="/media/"
# Uploaded profile pictures. MEDIA_ROOT can point at a persistent disk;
# on Render free tier the filesystem is ephemeral (uploads reset on redeploy)
# — attach a Render disk or move to Cloudinary/S3 for permanent storage.
MEDIA_ROOT=Path(os.environ.get("MEDIA_ROOT", BASE_DIR/"media"))
AVATAR_MAX_BYTES=5*1024*1024
DEFAULT_AUTO_FIELD="django.db.models.BigAutoField"
LOGIN_URL="login"; LOGIN_REDIRECT_URL="dashboard"; LOGOUT_REDIRECT_URL="index"
PAYSTACK_SECRET_KEY=os.environ.get("PAYSTACK_SECRET_KEY","")
PAYSTACK_PUBLIC_KEY=os.environ.get("PAYSTACK_PUBLIC_KEY","")
EMAIL_BACKEND=os.environ.get("EMAIL_BACKEND","django.core.mail.backends.console.EmailBackend")
DEFAULT_FROM_EMAIL=os.environ.get("DEFAULT_FROM_EMAIL","AkawoX <no-reply@akawox.local>")
# Render terminates TLS at its proxy and forwards the original scheme/host.
SECURE_PROXY_SSL_HEADER=("HTTP_X_FORWARDED_PROTO","https")
USE_X_FORWARDED_HOST=True
if not DEBUG:
    SESSION_COOKIE_SECURE=True; CSRF_COOKIE_SECURE=True

# --- AkawoX v7 fintech settings ---
from decimal import Decimal as _Decimal
# Flat withdrawal fee charged on wallet-to-bank withdrawals (shown before
# confirm). Default ₦0 — set WALLET_WITHDRAWAL_FEE in env to charge a fee.
WALLET_WITHDRAWAL_FEE=_Decimal(os.environ.get("WALLET_WITHDRAWAL_FEE","0"))
WALLET_TRANSFER_FEE=_Decimal(os.environ.get("WALLET_TRANSFER_FEE","0"))
# Daily limits per KYC tier (NGN). Tier 2 applies only after staff verify
# submitted details in Django admin — submitting details alone grants nothing.
# --- AkawoX v9 payout fees (approved): total 2% after each payout session ---
ORGANIZER_FEE_PERCENT=_Decimal(os.environ.get("ORGANIZER_FEE_PERCENT","1.5"))
PLATFORM_FEE_PERCENT=_Decimal(os.environ.get("PLATFORM_FEE_PERCENT","0.5"))
KYC_TIER_LIMITS={
    1:{"deposit":_Decimal("200000"),"withdrawal":_Decimal("50000"),"transfer":_Decimal("50000")},
    2:{"deposit":_Decimal("1000000"),"withdrawal":_Decimal("500000"),"transfer":_Decimal("500000")},
}
