# syntax=docker/dockerfile:1

# ============================================
# Stage 1: Builder - compile Python dependencies
# ============================================
FROM public.ecr.aws/docker/library/python:3.11-slim AS builder

WORKDIR /app

COPY pyproject.toml uv.lock ./

RUN apt-get update && \
    apt-get install -y --no-install-recommends gcc libc6-dev && \
    pip install --no-cache-dir --timeout=300 --retries=5 uv && \
    uv export --frozen --no-dev --no-emit-project --extra voice -o requirements.lock && \
    uv pip install --system -r requirements.lock && \
    rm -rf /var/lib/apt/lists/* /var/cache/apt/*

# ============================================
# Stage 2: Runtime - minimal production image
# ============================================
FROM public.ecr.aws/docker/library/python:3.11-slim
ARG INSTALL_DEBUGPY=false

WORKDIR /app

# Install runtime dependencies including Chromium for rrvideo/Puppeteer
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        ca-certificates \
        poppler-utils \
        libcap2-bin \
        ffmpeg \
        # LibreOffice for PPTX to PDF conversion
        libreoffice-impress \
        libreoffice-common \
        # Node.js for rrvideo
        nodejs \
        npm \
        # Chromium dependencies for Puppeteer
        chromium \
        fonts-liberation \
        libasound2 \
        libatk-bridge2.0-0 \
        libatk1.0-0 \
        libatspi2.0-0 \
        libcups2 \
        libdbus-1-3 \
        libdrm2 \
        libgbm1 \
        libgtk-3-0 \
        libnspr4 \
        libnss3 \
        libxcomposite1 \
        libxdamage1 \
        libxfixes3 \
        libxkbcommon0 \
        libxrandr2 \
        xdg-utils \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/* /var/cache/apt/* \
    && useradd -m -u 1000 appuser

# Set Puppeteer to use system Chromium (before installing rrvideo)
ENV PUPPETEER_SKIP_CHROMIUM_DOWNLOAD=true
ENV PUPPETEER_EXECUTABLE_PATH=/usr/bin/chromium

# Wrap chromium to always pass --no-sandbox (required for Docker)
RUN mv /usr/bin/chromium /usr/bin/chromium-real && \
    echo '#!/bin/bash\nexec /usr/bin/chromium-real --no-sandbox --disable-setuid-sandbox --disable-dev-shm-usage --disable-gpu "$@"' > /usr/bin/chromium && \
    chmod +x /usr/bin/chromium

# Create symlink for chromium-browser (old puppeteer versions look for this)
RUN ln -sf /usr/bin/chromium /usr/bin/chromium-browser

# Install rrvideo and puppeteer globally (skip chromium download since we use system chromium)
RUN npm install -g rrvideo puppeteer --unsafe-perm

# Copy installed Python packages from builder
COPY --from=builder /usr/local/lib/python3.11/site-packages /usr/local/lib/python3.11/site-packages
COPY --from=builder /usr/local/bin /usr/local/bin

# Download NLTK data and set capabilities
RUN python -c "import nltk; nltk.download('punkt_tab', download_dir='/usr/local/share/nltk_data')" && \
    setcap 'cap_net_bind_service=+ep' "$(readlink -f "$(which python3)")"

# Install debugpy for remote debugging in development
RUN if [ "$INSTALL_DEBUGPY" = "true" ]; then \
        pip install --no-cache-dir debugpy pytest pytest_asyncio watchfiles; \
    fi

# Copy application code with proper ownership (uses .dockerignore)
COPY --chown=appuser:appuser . .

# Copy Google Cloud credentials for Gemini TTS - for local only (uncomment)
# COPY --chown=appuser:appuser google-credentials.json /app/google-credentials.json

# Switch to non-root user for runtime
USER appuser
ENV HOME=/home/appuser

EXPOSE 80

CMD if [ "$INSTALL_DEBUGPY" = "true" ]; then \
        python -m debugpy --listen 0.0.0.0:5678 --wait-for-client \
        -m uvicorn main:app --host 0.0.0.0 --port 80 --reload; \
    else \
        python -m uvicorn main:app --host 0.0.0.0 --port 80 \
        --workers ${UVICORN_WORKERS:-1}; \
    fi
