# syntax=docker/dockerfile:1
# PBIRS Hub api and worker (one image, different commands). Ubuntu 24.04 LTS + Python 3.12.
FROM ubuntu:24.04

# APT_HTTPS=1: install packages over HTTPS (for build proxies that allow HTTPS only).
# The build proxy CA is passed as a secret and is not copied into the image:
#   docker build --secret id=buildca,src=proxy-ca.crt --build-arg APT_HTTPS=1 ...
# The corporate CA for runtime is mounted into /certs at start (see docker-entrypoint.sh).
ARG APT_HTTPS=0
ENV DEBIAN_FRONTEND=noninteractive ACCEPT_EULA=Y PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    PATH=/opt/venv/bin:$PATH

# ODBC Driver 18 for SQL Server (ReportServer database) + Kerberos for Windows authentication to PBIRS
RUN --mount=type=secret,id=buildca,required=false set -eux; \
    if [ "$APT_HTTPS" = "1" ]; then \
      sed -i 's#http://#https://#g' /etc/apt/sources.list.d/ubuntu.sources; \
      cp /run/secrets/buildca /tmp/build-ca.pem; chmod 644 /tmp/build-ca.pem; \
      echo 'Acquire::https::CaInfo "/tmp/build-ca.pem";' > /etc/apt/apt.conf.d/99build-ca; \
    fi; \
    apt-get update; \
    apt-get install -y --no-install-recommends ca-certificates curl gnupg python3 python3-venv \
        krb5-user libgssapi-krb5-2 unixodbc; \
    update-ca-certificates; \
    curl -fsSL $( [ -f /tmp/build-ca.pem ] && echo --cacert /tmp/build-ca.pem ) https://packages.microsoft.com/keys/microsoft.asc | gpg --dearmor -o /usr/share/keyrings/microsoft.gpg; \
    echo "deb [arch=amd64 signed-by=/usr/share/keyrings/microsoft.gpg] https://packages.microsoft.com/ubuntu/24.04/prod noble main" \
      > /etc/apt/sources.list.d/mssql.list; \
    apt-get update; \
    apt-get install -y --no-install-recommends msodbcsql18; \
    rm -f /etc/apt/apt.conf.d/99build-ca /tmp/build-ca.pem; \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
# the compiler and headers are needed only to build gssapi: install, build and remove in one layer
RUN --mount=type=secret,id=buildca,required=false set -eux; \
    if [ -f /run/secrets/buildca ]; then export PIP_CERT=/run/secrets/buildca; fi; \
    if [ "$APT_HTTPS" = "1" ]; then \
      cp /run/secrets/buildca /tmp/build-ca.pem; chmod 644 /tmp/build-ca.pem; \
      echo 'Acquire::https::CaInfo "/tmp/build-ca.pem";' > /etc/apt/apt.conf.d/99build-ca; \
    fi; \
    apt-get update; \
    apt-get install -y --no-install-recommends gcc python3-dev libkrb5-dev; \
    python3 -m venv /opt/venv; \
    pip install --no-cache-dir --upgrade pip; \
    pip install --no-cache-dir -r requirements.txt; \
    apt-get purge -y gcc python3-dev libkrb5-dev; \
    apt-get autoremove -y; \
    rm -f /etc/apt/apt.conf.d/99build-ca /tmp/build-ca.pem; \
    rm -rf /var/lib/apt/lists/*

COPY app ./app
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod 755 /usr/local/bin/docker-entrypoint.sh

RUN useradd --system --uid 10001 hub
USER hub
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health')"
ENTRYPOINT ["docker-entrypoint.sh"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
