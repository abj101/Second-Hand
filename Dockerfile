# Dev image for Second Hand. The ROM is never part of the image: mount it at run time
# (docker compose mounts the whole repo, so Rom/ is picked up from your checkout).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app

WORKDIR /app

# Dependencies first, so editing code does not reinstall them.
COPY requirements.txt ./
# The walkable net (player/eyes.py) is tiny: the CPU build of torch, not the multi-GB CUDA one.
RUN pip install torch --index-url https://download.pytorch.org/whl/cpu
RUN pip install -r requirements.txt "pytest>=8.3.0" "pytest-xdist>=3.6" pytest-cov

# Non-root user. UID/GID can match yours on Linux so files written to runs/ stay yours.
ARG UID=1000
ARG GID=1000
RUN groupadd -g "$GID" app && useradd -m -u "$UID" -g "$GID" -s /bin/bash app

COPY --chown=app:app . .
USER app

EXPOSE 8765
CMD ["python", "-m", "pytest", "-q"]
