FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY pyproject.toml /tmp/signing-service-pyproject.toml
RUN python -c 'import subprocess,sys,tomllib; p=tomllib.load(open("/tmp/signing-service-pyproject.toml","rb")); subprocess.check_call([sys.executable,"-m","pip","install",*p["project"]["dependencies"]])'
COPY . /app/signing_service
RUN useradd --system --uid 10001 signer
USER signer
EXPOSE 18888
HEALTHCHECK --interval=15s --timeout=3s --start-period=10s --retries=4 CMD ["python", "-c", "import json,urllib.request; assert json.load(urllib.request.urlopen('http://127.0.0.1:18888/health',timeout=2))['status']=='ok'"]
CMD ["python", "-m", "uvicorn", "signing_service.api:app", "--host", "127.0.0.1", "--port", "18888", "--workers", "4", "--no-access-log"]
