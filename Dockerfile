FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /code

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY ./app ./app
COPY ./scripts ./scripts
COPY ./migrations ./migrations
COPY ./alembic.ini ./alembic.ini

RUN mkdir -p /code/uploads /code/cache

# Normalize Railway MySQL URL (mysql:// -> mysql+pymysql://) and bind to Railway's $PORT
CMD ["sh", "-c", "if [ -z \"$DATABASE_URL\" ] && [ -n \"$MYSQL_URL\" ]; then export DATABASE_URL=\"$MYSQL_URL\"; fi; case \"$DATABASE_URL\" in mysql://*) export DATABASE_URL=\"mysql+pymysql://${DATABASE_URL#mysql://}\" ;; esac; exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
