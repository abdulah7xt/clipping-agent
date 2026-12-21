FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    CLIPAGENT_DATA_DIR=/app/data \
    CLIPAGENT_OUT_DIR=/app/out \
    CLIPAGENT_CAMPAIGNS_DIR=/app/campaigns

# FFmpeg (with libass + libx264) for rendering and fonts for burned-in subtitles.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg fonts-liberation fontconfig \
    && fc-cache -f \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt ./
RUN python -m pip install -r requirements.txt

COPY clipagent ./clipagent
COPY campaigns ./campaigns

RUN useradd --create-home --uid 10001 clipagent \
    && mkdir -p /app/data /app/out \
    && chown -R clipagent:clipagent /app/data /app/out
USER clipagent

ENTRYPOINT ["python", "-m", "clipagent"]
CMD ["doctor"]
