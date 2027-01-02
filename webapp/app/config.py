import os
from datetime import timedelta


class Config:
    APP_ENV = os.getenv("APP_ENV", "dev")  # dev | staging | prod
    KIBANA_PORT = int(os.getenv("KIBANA_PORT", "5601"))
    KIBANA_INTERNAL_URL = os.getenv("KIBANA_INTERNAL_URL", "http://kibana:5601")
    SECRET_KEY = os.getenv("FLASK_SECRET_KEY", "dev-only-change-me")
    # sign-in (SCRUM-32): Redis session with an opaque cookie, 8 hours from sign-in; set SESSION_COOKIE_SECURE=1 once served over HTTPS
    PERMANENT_SESSION_LIFETIME = timedelta(hours=8)
    SESSION_REFRESH_EACH_REQUEST = False
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = os.getenv("SESSION_COOKIE_SECURE", "0") == "1"
    ES_URL = os.getenv("ES_URL", "http://localhost:9200")
    MONGO_URL = os.getenv("MONGO_URL", "mongodb://localhost:27017")
    MONGO_DB = os.getenv("MONGO_DB", "sentinelops")
    REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
    WATCH_DIR = os.getenv("WATCH_DIR", "/data/watch")
    STAGING_DIR = os.getenv("STAGING_DIR", "/data/staging")
    MAX_CONTENT_LENGTH = int(os.getenv("MAX_UPLOAD_MB", "50")) * 1024 * 1024
    ALLOWED_COUNTRIES = tuple(c.strip() for c in os.getenv("ALLOWED_COUNTRIES", "TN").split(",") if c.strip())
    INDEX_PATTERN = "security-logs-*"
    STARTUP_CHECK = os.getenv("STARTUP_CHECK", "1") == "1"  # log ES/Mongo/Redis reachability at boot
    # ingestion reconciler (SCRUM-23)
    RECONCILE_INTERVAL_S = float(os.getenv("RECONCILE_INTERVAL_S", "5"))
    RECONCILE_STALL_S = float(os.getenv("RECONCILE_STALL_S", "120"))      # no new ES doc for this long => partial/failed
    RECONCILE_RECHECK_S = float(os.getenv("RECONCILE_RECHECK_S", "3600"))  # partial/failed are re-checked this long
    RECONCILE_BATCH = int(os.getenv("RECONCILE_BATCH", "200"))
    # log search (SCRUM-24)
    LOGS_DEFAULT_WINDOW_DAYS = int(os.getenv("LOGS_DEFAULT_WINDOW_DAYS", "30"))
    LOGS_MAX_WINDOW_DAYS = int(os.getenv("LOGS_MAX_WINDOW_DAYS", "90"))
    LOGS_EXPORT_MAX_ROWS = int(os.getenv("LOGS_EXPORT_MAX_ROWS", "10000"))
    HISTORY_ASYNC = True  # save search_history in a background thread so a slow Mongo never delays a search
    # health checks and stats (SCRUM-25)
    LOGSTASH_URL = os.getenv("LOGSTASH_URL", "http://logstash:9600")  # internal monitoring API (compose service name)
    LOGSTASH_INPUT_ADDR = os.getenv("LOGSTASH_INPUT_ADDR", "logstash:5044")  # stream input: fallback when the API is unresponsive
    LOGSTASH_PIPELINES = tuple(p.strip() for p in os.getenv("LOGSTASH_PIPELINES", "csv,json,txt,stream").split(",") if p.strip())
    STATS_CACHE_TTL_S = int(os.getenv("STATS_CACHE_TTL_S", "30"))
    STATS_DEFAULT_DAYS = int(os.getenv("STATS_DEFAULT_DAYS", "30"))
    STATS_MAX_DAYS = int(os.getenv("STATS_MAX_DAYS", "90"))
