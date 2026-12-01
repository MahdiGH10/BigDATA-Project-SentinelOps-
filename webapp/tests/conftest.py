import os

# Unit tests mock ES/Mongo/Redis: skip the real boot-time connectivity probe (it would wait on timeouts).
os.environ.setdefault("STARTUP_CHECK", "0")
