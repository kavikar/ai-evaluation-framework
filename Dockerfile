# AERE API / CLI image. Build: docker build -t aere .
FROM python:3.12-slim AS build
WORKDIR /src
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir --upgrade pip build \
 && python -m build --wheel --outdir /wheels

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    AERE_DATABASE_URL=sqlite:////data/aere.db
COPY --from=build /wheels /wheels
RUN pip install --no-cache-dir "$(ls /wheels/*.whl)[postgres]" && rm -rf /wheels \
 && useradd --uid 10001 --create-home --shell /usr/sbin/nologin aere \
 && mkdir /data && chown aere /data
USER aere
WORKDIR /home/aere
VOLUME ["/data"]
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health').status==200 else 1)"
ENTRYPOINT ["aere"]
CMD ["serve", "--host", "0.0.0.0", "--port", "8000"]
