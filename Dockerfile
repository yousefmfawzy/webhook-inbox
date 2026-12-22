FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv

# Before the code, so that a code change does not install everything again.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY alembic.ini .
COPY migrations migrations
COPY app app
COPY demo demo

RUN useradd --system --no-create-home inbox
USER inbox

CMD ["uvicorn", "app.api:app", "--host", "0.0.0.0", "--port", "8000"]
