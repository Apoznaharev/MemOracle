FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 VIPS_CONCURRENCY=1 MALLOC_ARENA_MAX=2
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && pip check
COPY *.py phrases.txt ./
USER 10001:10001
RUN python -c "import oracle,pyvips; print(pyvips.version(0))"
CMD ["python","oracle.py"]
