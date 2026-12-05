# Dockerfile do frontend BeautyTime (Reflex 0.10.0, Python 3.11).
#
# O que ele faz: instala Node.js 20 (o Reflex precisa dele para compilar o
# frontend), instala as dependências Python e sobe o app em modo produção
# (`reflex run --env prod`), servindo backend na porta 8000 e frontend na
# porta 3000.
#
# Uso (na raiz do repositório):
#   docker build -f frontend/Dockerfile -t beautytime-frontend .
#   docker run --rm -p 3000:3000 -p 8000:8000 \
#     -e BEAUTYTIME_XANO_AUTH_URL="https://SEU-WORKSPACE.n7.xano.io/api:..." \
#     -e BEAUTYTIME_XANO_MEMBERS_URL="https://..." \
#     -e BEAUTYTIME_XANO_CATALOG_URL="https://..." \
#     -e BEAUTYTIME_XANO_AGENDA_URL="https://..." \
#     -e BEAUTYTIME_XANO_PLATFORM_URL="https://..." \
#     -e BEAUTYTIME_REQUIRE_XANO_ENV=1 \
#     -e REFLEX_API_URL="https://api.seu-dominio.com.br" \
#     beautytime-frontend
#
# NÃO copie um arquivo `.env` com valores reais para dentro da imagem.
# Passe as variáveis com `-e` ou com o mecanismo de segredos do provedor.
# Ver o passo a passo completo em docs/deploy.md.
#
# Este Dockerfile ainda NÃO foi testado com `docker build` neste ambiente
# (não há Docker instalado aqui). Antes do primeiro deploy real, rode o build
# e o teste de fumaça descritos em docs/deploy.md.

FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# Node.js 20: exigido pelo Reflex para compilar o frontend.
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl ca-certificates gnupg \
    && curl -fsSL https://deb.nodesource.com/setup_20.x | bash - \
    && apt-get install -y --no-install-recommends nodejs \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt ./
RUN pip install -r requirements.txt

COPY frontend/ ./frontend/
COPY frontend/.env.example ./frontend/.env.example

WORKDIR /app/frontend

EXPOSE 3000 8000

# Modo produção: compila o frontend e serve backend + frontend.
CMD ["python", "-m", "reflex", "run", "--env", "prod"]
