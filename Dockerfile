FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 MINT_BIND=0.0.0.0 MINT_DB=/data/monitor.sqlite3
RUN apt-get update && apt-get install -y --no-install-recommends curl iputils-ping iperf3 ca-certificates && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 mint && useradd --uid 10001 --gid mint --no-create-home mint \
    && mkdir -p /data /app && chown mint:mint /data /app
WORKDIR /app
COPY --chown=mint:mint mintmonitor /app/mintmonitor
USER mint
EXPOSE 8080
VOLUME ["/data"]
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s CMD ["python", "-c", "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:'+os.environ.get('MINT_PORT','8080')+'/healthz',timeout=3).read()"]
CMD ["python", "-m", "mintmonitor"]
