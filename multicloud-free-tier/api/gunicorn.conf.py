"""Production gunicorn settings (loaded by the Dockerfile CMD)."""
import os

bind = "0.0.0.0:8000"
workers = int(os.getenv("WEB_CONCURRENCY", "4"))
timeout = 60
# Proxies whose X-Forwarded-Proto gunicorn trusts; client IPs come from ProxyFix (TRUST_PROXY_HOPS).
forwarded_allow_ips = os.getenv("FORWARDED_ALLOW_IPS", "127.0.0.1,::1")
accesslog = "-"
