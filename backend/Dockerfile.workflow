# syntax=docker/dockerfile:1

# ============================================
# Optimization Workflow Lambda — Container Image
# ============================================
# Lightweight image for Step Functions Lambda steps.
# Does NOT include Chromium, ffmpeg, LibreOffice, or Node.js
# (those are only needed by the ECS service for video/doc processing).
#
# Build:
#   docker build -f Dockerfile.workflow -t hobbes-workflow-lambda .
#
# The Lambda handler entry point is:
#   lambda_handlers.workflow_step_handler.lambda_handler

# ── Stage 1: Builder ─────────────────────────────────────────────────
# Use the same Amazon Linux 2023-based Lambda image for building so that
# C extensions (e.g. cryptography, numpy) are compiled against the same
# glibc as the runtime — avoids ImportError / symbol-lookup failures.
FROM public.ecr.aws/lambda/python:3.12 AS builder

WORKDIR /tmp/build

COPY pyproject.toml uv.lock ./

# Install build tools + uv, then export and install deps.
# The Lambda base image uses microdnf (AL2023).
RUN dnf install -y gcc gcc-c++ make && \
    pip install --no-cache-dir --timeout=300 --retries=5 uv && \
    uv export --frozen --no-dev --no-emit-project -o requirements.lock && \
    pip install --no-cache-dir -r requirements.lock && \
    dnf clean all

# ── Stage 2: Lambda runtime ──────────────────────────────────────────
FROM public.ecr.aws/lambda/python:3.12

# Copy installed Python packages from builder (same base image, same paths).
COPY --from=builder /var/lang/lib/python3.12/site-packages /var/lang/lib/python3.12/site-packages
COPY --from=builder /var/lang/bin /var/lang/bin

# Download NLTK data (used by some evaluators)
RUN python -c "import nltk; nltk.download('punkt_tab', download_dir='/usr/local/share/nltk_data')" 2>/dev/null || true

# Copy application code into the Lambda task root
COPY . ${LAMBDA_TASK_ROOT}/

# Lambda handler: module_path.function_name
CMD ["lambda_handlers.workflow_step_handler.lambda_handler"]
