"""Production Gunicorn WSGI configuration for SkyDine."""

import multiprocessing
import os

port = os.getenv("FLASK_PORT", "5000")
bind = f"127.0.0.1:{port}"
workers = int(os.getenv("GUNICORN_WORKERS", max(2, min(4, multiprocessing.cpu_count() * 2 + 1))))
threads = int(os.getenv("GUNICORN_THREADS", 2))
worker_class = "gthread"
timeout = 60
graceful_timeout = 30
keepalive = 5

accesslog = "-"
errorlog = "-"
loglevel = os.getenv("LOG_LEVEL", "info").lower()
capture_output = True
