FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1
COPY ops/requirements.txt .
RUN pip install --disable-pip-version-check --no-cache-dir --only-binary=:all: --require-hashes -r requirements.txt && mkdir -p /var/lib/skillhub && chown 10001:10001 /var/lib/skillhub
RUN python -c "import urllib.request;urllib.request.urlretrieve('https://deb.debian.org/debian/pool/main/s/sqlite3/libsqlite3-0_3.55.0-1_arm64.deb','/tmp/sqlite.deb')" && echo '3c075144b1c8826fc73139fa69d2ed1f85d592d6fafc508d89a85bd157866d11  /tmp/sqlite.deb' | sha256sum -c - && dpkg-deb -x /tmp/sqlite.deb /opt/sqlite && rm /tmp/sqlite.deb
ENV LD_LIBRARY_PATH=/opt/sqlite/usr/lib/aarch64-linux-gnu
RUN python -c "import sqlite3;assert sqlite3.sqlite_version=='3.55.0'"
COPY server server
USER 10001:10001
CMD ["python","-m","uvicorn","server.main:app","--no-access-log","--no-proxy-headers","--host","0.0.0.0","--port","8080"]
