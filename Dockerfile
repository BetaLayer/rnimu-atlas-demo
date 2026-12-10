FROM python:3.12-slim-bookworm
WORKDIR /app
RUN sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources \
    && apt-get update && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 atlas && useradd --uid 10001 --gid atlas --no-create-home atlas \
    && install -d -m 700 -o atlas -g atlas /data
COPY service/requirements.txt service/requirements.txt
COPY scripts/pilot-constraints.txt scripts/check-pilot-versions.py scripts/
RUN python -m pip install --no-cache-dir --only-binary=:all: \
        -c scripts/pilot-constraints.txt -r service/requirements.txt \
    && python -m pip check && python scripts/check-pilot-versions.py
COPY service service
COPY model model
COPY forma forma
COPY scripts/pilot_app.py scripts/
RUN chmod -R a+rX /app && chmod 755 forma/forma \
    && echo 'f746dc80c35120c52539c4c85950b7e877a770a447d2eabd75e1937aa2159e31  forma/forma' | sha256sum --check
ENV PYTHONPATH=/app/service PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    RNIMU_DATA=/data RNIMU_PROJECT_ROOT=/app RNIMU_TELEGRAM_CLIENT_ID=9124928572 \
    RNIMU_PUBLIC_ENROLLMENT=1 RNIMU_COOKIE_SECURE=1 \
    OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 OPENCV_FOR_THREADS_NUM=1
USER atlas
VOLUME ["/data"]
EXPOSE 3000
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:3000/api/health', timeout=3).close()"
CMD ["python", "-m", "uvicorn", "pilot_app:create_app", "--factory", "--app-dir", "/app/scripts", "--host", "0.0.0.0", "--port", "3000", "--workers", "1", "--no-proxy-headers", "--no-access-log"]
