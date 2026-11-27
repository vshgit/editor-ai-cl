# app (FastAPI) and worker share one image.
# Ubuntu 24.04: the same ffmpeg 6.1 (zscale, libass) and Python 3.12 as the TASK-01 benchmarks.
FROM ubuntu:24.04
ENV DEBIAN_FRONTEND=noninteractive PYTHONUNBUFFERED=1 PATH=/opt/venv/bin:$PATH
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg python3.12 python3.12-venv ca-certificates \
    fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/* \
 && python3.12 -m venv /opt/venv
WORKDIR /srv
COPY requirements.txt requirements-dev.txt requirements-ml.txt ./
ARG DEV=0
RUN pip install --no-cache-dir --extra-index-url https://download.pytorch.org/whl/cpu -r requirements-ml.txt \
 && pip install --no-cache-dir -r requirements.txt \
 && if [ "$DEV" = "1" ]; then pip install --no-cache-dir -r requirements-dev.txt; fi
COPY app ./app
# uid 1000 = the ubuntu user that owns /data on the server and the tusd user
USER 1000:1000
CMD ["uvicorn", "app.web:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
