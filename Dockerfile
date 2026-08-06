FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml README.md ./
COPY poeflip ./poeflip
COPY fixtures ./fixtures
RUN pip install --no-cache-dir .

# The package installs into site-packages, so the fixtures it would normally
# find beside the source are not there. Point at the copy above instead.
# The cache holds the trade API's static id table and only needs to outlive a
# request, not the container.
ENV POEFLIP_FIXTURES_DIR=/app/fixtures \
    POEFLIP_CACHE_DIR=/tmp/poeflip-cache \
    POEFLIP_HOST=0.0.0.0 \
    POEFLIP_PORT=8080 \
    PYTHONUNBUFFERED=1

RUN useradd --create-home --uid 10001 poeflip
USER poeflip

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8080/api/health').read()"

CMD ["python", "-m", "poeflip"]
