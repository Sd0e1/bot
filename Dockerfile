# FAISAL SP bot — minimal image.
# Everything is pure Python: the bot both mints (ECDSA P-256) and verifies
# keys without keygen.exe, so this runs the same on Linux and Windows.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONIOENCODING=utf-8

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY bot.py .
COPY keys_pool.txt .

# Mount these at run time so state survives a container rebuild:
#   bot_config.json  users.json  license_priv.bin  keys_pool.txt

CMD ["python", "-u", "bot.py"]
