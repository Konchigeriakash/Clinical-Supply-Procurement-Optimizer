FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1 COCYTUS_DB=/app/runtime/cocytus.db COCYTUS_FRONTEND_DIR=/app/frontend
COPY pyproject.toml requirements.lock ./
COPY src ./src
RUN pip install --no-cache-dir -c requirements.lock setuptools==80.9.0 wheel==0.45.1 \
    && pip install --no-cache-dir --no-build-isolation -c requirements.lock .
COPY frontend ./frontend
COPY data ./data
RUN useradd --system --uid 10001 cocytus \
    && mkdir -p /app/runtime/logs \
    && ln -s /app/runtime/logs /app/logs \
    && chown -R cocytus /app/runtime
USER cocytus
EXPOSE 8000
CMD ["uvicorn", "cocytus.api:app", "--host", "0.0.0.0", "--port", "8000"]
