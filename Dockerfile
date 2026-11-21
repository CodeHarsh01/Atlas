# ==============================================================================
# ATLAS V2 - Production Dockerfile for Daily EOD Paper Trading Cloud Daemon
# ==============================================================================
FROM python:3.11-slim

# Prevent Python from writing .pyc files and enable unbuffered terminal output
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Kolkata \
    DEBIAN_FRONTEND=noninteractive

WORKDIR /app

# Install OS-level dependencies (tzdata for IST timezone and curl for health checks)
RUN apt-get update && apt-get install -y --no-install-recommends \
    tzdata \
    curl \
    ca-certificates \
    && ln -fs /usr/share/zoneinfo/Asia/Kolkata /etc/localtime \
    && dpkg-reconfigure -f noninteractive tzdata \
    && rm -rf /var/lib/apt/lists/*

# Install Python requirements
COPY requirements.txt /app/
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

# Copy application source code
COPY . /app/

# Expose default HTTP health probe port
EXPOSE 8080

# Configure container health probe
HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=3 \
    CMD python health_check.py || exit 1

# Default cloud daemon command
CMD ["python", "server.py"]
