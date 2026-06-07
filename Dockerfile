# syntax=docker/dockerfile:1
FROM python:3.11-slim

# Avoid .pyc files, unbuffered stdout so logs appear immediately in `docker logs`.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Install deps first (better layer caching).
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy the source.
COPY . .

EXPOSE 8000

# Production server. 2 workers x 4 threads is a sensible small default.
# run:app  ->  the `app` object in run.py
CMD ["gunicorn", "--bind", "0.0.0.0:8000", "--workers", "2", "--threads", "4", \
     "--timeout", "120", "--access-logfile", "-", "run:app"]
