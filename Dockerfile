FROM python:3.13-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY exporter.py endpoints.json ./
COPY tests/ ./tests/
ENTRYPOINT ["python", "exporter.py"]
