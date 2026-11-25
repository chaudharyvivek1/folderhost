# Runs folderhost inside a container: the container IS the jail.
# Only the folder you mount at /box is visible to commands.
FROM python:3.12-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends git curl ca-certificates ripgrep \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY folderhost ./folderhost

ENV FOLDERHOST_ROOT=/box \
    FOLDERHOST_HOST=0.0.0.0 \
    FOLDERHOST_PORT=8787 \
    FOLDERHOST_SANDBOX=none \
    PYTHONUNBUFFERED=1

EXPOSE 8787
CMD ["python", "-m", "folderhost", "serve"]
