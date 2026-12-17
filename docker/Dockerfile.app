FROM mcr.microsoft.com/dotnet/runtime:9.0-noble

# Install Python and core dependencies
RUN apt-get update && apt-get install -y \
    python3 \
    python3-pip \
    libicu-dev \
    curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Core environment settings
ENV PYTHONPATH=/app \
    PORT=58101 \
    LOG_LEVEL=INFO \
    PYTHON_EXE=python3

# Shared binaries
COPY bin /app/bin

# Install app dependencies
COPY requirements.txt .
COPY pyproject.toml .
RUN pip install --no-cache-dir -r requirements.txt --break-system-packages

# Copy source
COPY src /app/src

# Install project package in editable mode
RUN pip install --break-system-packages -e .

EXPOSE 58101

# Set default app entrypoint to start API
ENTRYPOINT ["python3", "-m", "uvicorn", "csf_downloader.web.main:app", "--host", "0.0.0.0", "--port", "58101"]
