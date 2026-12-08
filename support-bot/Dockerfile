FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TZ=Africa/Cairo
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg tzdata tesseract-ocr tesseract-ocr-ara && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml ./
COPY app ./app
RUN pip install --no-cache-dir .
COPY config ./config
# kb/ و data/ تُركَّب كمجلدات من الخادم (لا تدخل الصورة لأنها مستندات داخلية)
CMD ["python", "-m", "app.main"]
