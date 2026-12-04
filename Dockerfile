FROM python:3.12-slim

# TZ: o "hoje" do container é o do negócio (o app também usa APP_TIMEZONE, sem depender do sistema)
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TZ=America/Sao_Paulo APP_TIMEZONE=America/Sao_Paulo
WORKDIR /srv

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# usuário sem privilégios
RUN useradd --create-home --uid 1000 app

# modelo de embeddings dos contratos (bge-m3, ~2,2 GB) dentro da imagem: o bot não baixa nada ao subir.
# Vem antes do código para o download ficar em cache entre builds.
ENV MODELOS_DIR=/srv/modelos
COPY app/__init__.py app/embeddings.py ./app/
RUN python -m app.embeddings && chown -R app:app /srv/modelos
ENV HF_HUB_OFFLINE=1

COPY app ./app
COPY scripts ./scripts

USER app
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
