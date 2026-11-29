FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    CEREBRO_ASGI=1 \
    CEREBRO_BACKEND=llama_cpp \
    PORT=7860 \
    CMAKE_ARGS="-DGGML_NATIVE=OFF"

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential cmake git && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

COPY cerebro.py protocolo.py ./
EXPOSE 7860
CMD ["uvicorn", "cerebro:app", "--host", "0.0.0.0", "--port", "7860"]
