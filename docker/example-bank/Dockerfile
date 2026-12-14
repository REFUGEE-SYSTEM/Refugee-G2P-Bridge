FROM python:3.12.11-alpine3.22@sha256:efcdfa6a6b2fd2afb9c7dfa9a5b288a6f68338b5cfdebe6b637d986067d85757

ARG FASTAPI_COMMON_COMMIT=9cf451311e0df2e4efed93531788120a5eeec60d

RUN apk add --no-cache curl git libmagic

WORKDIR /app

RUN pip install --upgrade pip setuptools && \
    pip install --no-cache-dir \
        "greenlet==3.5.6" \
        "jinja2==3.1.6" \
        "packaging==26.3" \
        "asyncpg==0.32.0" \
        "psycopg2-binary==2.9.13" \
        "psycopg[binary]==3.3.9" \
        "celery[redis]==5.7.0" \
        "httpx==0.29.0" \
        "orjson==3.13.0" \
        "fastnanoid==0.4.3" \
        "python-magic==0.4.27" \
        "mt-940==5.1.3" \
        "requests==2.34.2" \
        "gunicorn==22.0.0" \
        "git+https://github.com/openg2p/openg2p-fastapi-common@${FASTAPI_COMMON_COMMIT}#subdirectory=openg2p-fastapi-common" \
        "git+https://github.com/openg2p/openg2p-fastapi-common@${FASTAPI_COMMON_COMMIT}#subdirectory=openg2p-fastapi-auth" \
        "git+https://github.com/openg2p/openg2p-fastapi-common@${FASTAPI_COMMON_COMMIT}#subdirectory=openg2p-fastapi-auth-models" \
        "git+https://github.com/openg2p/openg2p-fastapi-common@${FASTAPI_COMMON_COMMIT}#subdirectory=openg2p-fastapi-partner-auth"

COPY vendor/bridge/example-bank /src/example-bank

RUN pip install --no-cache-dir --no-deps \
        /src/example-bank/openg2p-example-bank-models \
        /src/example-bank/openg2p-example-bank-api \
        /src/example-bank/openg2p-example-bank-celery-workers \
        /src/example-bank/openg2p-example-bank-celery-beat-producers

ENV PYTHONUNBUFFERED=1
