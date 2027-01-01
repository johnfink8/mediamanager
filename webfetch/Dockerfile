FROM python:3.11-slim-bookworm AS egress
ENV PYTHONUNBUFFERED=1
RUN useradd --create-home egress
USER egress
WORKDIR /app
COPY egress.py ./
HEALTHCHECK --interval=30s --start-interval=1s --start-period=15s CMD ["python", "-c", "import socket; socket.create_connection(('127.0.0.1', 8888), 2)"]
CMD ["python", "egress.py"]

# Runs Chromium with its sandbox on, which needs the seccomp profile next to this
# file (Playwright's: Docker's default plus user namespaces).
FROM python:3.11-slim-bookworm AS browser
ENV PYTHONUNBUFFERED=1 PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
WORKDIR /app
COPY requirements.txt ./
# libatomic1 is for Playwright's bundled node.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libatomic1 \
    && pip install --no-cache-dir -r requirements.txt \
    && playwright install --with-deps --no-shell chromium \
    && rm -rf /var/lib/apt/lists/*
RUN useradd --create-home browser
COPY *.js *.py ./
USER browser
HEALTHCHECK --interval=30s --start-interval=1s --start-period=30s CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:9100/healthz', timeout=3)"]
CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "9100"]

FROM browser AS test
USER root
COPY requirements-test.txt ./
RUN pip install --no-cache-dir -r requirements-test.txt
USER browser
COPY tests ./tests
CMD ["python", "-m", "pytest", "--asyncio-mode=auto", "-p", "no:cacheprovider", "-n", "4", "-q", "tests"]

FROM browser
