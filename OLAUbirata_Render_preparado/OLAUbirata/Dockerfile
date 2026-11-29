# Imagem leve para Render Free: não instala nem baixa GGUF.
# Para inferência com modelo próprio, veja Dockerfile.render-gguf.
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \\
    PYTHONUNBUFFERED=1 \\
    CEREBRO_ASGI=1 \\
    CEREBRO_BACKEND=eco \\
    HF_HOME=/tmp/huggingface

WORKDIR /app
COPY requirements-render.txt ./requirements.txt
RUN pip install --no-cache-dir --upgrade pip && \\
    pip install --no-cache-dir -r requirements.txt

COPY cerebro.py protocolo.py ./
EXPOSE 10000
CMD ["sh", "-c", "exec uvicorn cerebro:app --host 0.0.0.0 --port ${PORT:-10000} --workers 1"]
