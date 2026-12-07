FROM python:3.14-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY main.py config.py config.toml ./
COPY bot/ ./bot/
COPY collectors/ ./collectors/
COPY database/ ./database/
COPY utils/ ./utils/

RUN groupadd --gid 10001 secnews \
    && useradd --uid 10001 --gid secnews --no-create-home \
       --shell /usr/sbin/nologin secnews \
    && install -d -o secnews -g secnews /app/data /app/logs

USER secnews
CMD ["python", "main.py"]
