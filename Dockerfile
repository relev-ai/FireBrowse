# syntax=docker/dockerfile:1
FROM python:3.12-slim-bookworm AS guest
ARG PLAYWRIGHT_VERSION=1.66.0
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright PYTHONDONTWRITEBYTECODE=1
RUN apt-get update && apt-get install -y --no-install-recommends iproute2 util-linux tini ca-certificates fonts-liberation libatomic1 && pip install --no-cache-dir 'fastapi>=0.128,<1' 'uvicorn>=0.39,<1' "playwright==${PLAYWRIGHT_VERSION}" && python -m playwright install --with-deps chromium && useradd --uid 1000 --create-home --shell /bin/sh browser && rm -rf /var/lib/apt/lists/* /root/.cache
COPY src/models.py guest/worker.py guest/downloads.py guest/uploads.py /opt/guest/
COPY scripts/guest-init /usr/local/sbin/guest-init
RUN chmod 755 /usr/local/sbin/guest-init

FROM python:3.12-slim-bookworm AS artifacts
ARG FC_VERSION=v1.19.0
ARG FC_RELEASE_SHA256=
ARG FC_KERNEL_URL=
ARG FC_KERNEL_SHA256=
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates e2fsprogs xz-utils && rm -rf /var/lib/apt/lists/*
COPY scripts/build-artifacts.py /build-artifacts.py
COPY --from=guest / /guest/
RUN mkdir -p /artifacts && python /build-artifacts.py && size=$(du -sm /guest | cut -f1) && truncate -s "$((size+1200))M" /artifacts/rootfs.ext4 && mkfs.ext4 -q -F -m 0 -d /guest /artifacts/rootfs.ext4 && chmod 444 /artifacts/vmlinux /artifacts/rootfs.ext4 && sha256sum /artifacts/vmlinux /artifacts/rootfs.ext4 > /artifacts/images.sha256

FROM python:3.12-slim-bookworm AS common
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN pip install --no-cache-dir 'fastapi>=0.128,<1' 'uvicorn>=0.39,<1' 'httpx==0.28.1' 'python-multipart>=0.0.9,<1' && pip check
WORKDIR /app
COPY src/models.py src/download_transport.py src/version.py /app/

FROM common AS runner
ARG BUILD_VERSION=0.1.0
ARG BUILD_REVISION=unknown
LABEL org.opencontainers.image.title="FireBrowse runner" org.opencontainers.image.description="Privileged Firecracker VM lifecycle worker for FireBrowse." org.opencontainers.image.source="https://github.com/relev-ai/FireBrowse" org.opencontainers.image.version="${BUILD_VERSION}" org.opencontainers.image.revision="${BUILD_REVISION}" org.opencontainers.image.licenses="Apache-2.0"
RUN apt-get update && apt-get install -y --no-install-recommends iproute2 iptables coreutils ca-certificates && rm -rf /var/lib/apt/lists/* && mkdir -p /control /vmstate
COPY --from=artifacts /artifacts/ /artifacts/
COPY --from=artifacts /usr/local/bin/firecracker /usr/local/bin/firecracker
COPY src/runner.py /app/
CMD ["python","/app/runner.py"]

FROM common AS api
ARG BUILD_VERSION=0.1.0
ARG BUILD_REVISION=unknown
LABEL org.opencontainers.image.title="FireBrowse API" org.opencontainers.image.description="Self-hosted browser automation API for FireBrowse." org.opencontainers.image.source="https://github.com/relev-ai/FireBrowse" org.opencontainers.image.version="${BUILD_VERSION}" org.opencontainers.image.revision="${BUILD_REVISION}" org.opencontainers.image.licenses="Apache-2.0"
RUN groupadd -g 10000 firebrowse && useradd -u 10000 -g 10000 -m firebrowse && mkdir -p /data /control && chown 10000:10000 /data /control
COPY scripts/build-docs.py /build-docs.py
RUN python /build-docs.py && rm /build-docs.py
COPY src/api.py src/api_docs.py /app/
COPY src/ui /app/ui
USER 10000:10000
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=15s --retries=3 CMD python -c "import urllib.request,sys; r=urllib.request.urlopen('http://127.0.0.1:8000/health',timeout=4); sys.exit(0 if r.status==200 else 1)"
CMD ["uvicorn","api:app","--host","0.0.0.0","--port","8000","--no-access-log","--limit-concurrency","128","--workers","1"]
