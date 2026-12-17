FROM python:3.10-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Ho_Chi_Minh \
    SMART_HOME_DB_PATH=/app/data/smart_home.db

WORKDIR /app

# Cài đặt thư viện Python trước để tận dụng Docker build cache
COPY requirements.txt ./
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt

# Sao chép mã nguồn Backend & giao diện Web HTML (.env đã bị loại trừ qua .dockerignore)
COPY *.py ./
COPY frontend-web ./frontend-web

# Thư mục lưu bền vững cho SQLite smart_home.db (gắn volume từ docker-compose)
RUN mkdir -p /app/data

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)" || exit 1

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
