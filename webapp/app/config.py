import os


class Config:
    APP_ENV = os.getenv("APP_ENV", "dev")  # dev | staging | prod
    SECRET_KEY = os.getenv("FLASK_SECRET_KEY", "dev-only-change-me")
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
