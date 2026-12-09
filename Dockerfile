FROM python:3.12-slim@sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b AS project-deps
ENV PATH="/opt/project/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/tmp
WORKDIR /project
COPY requirements.txt .
RUN python -m venv /opt/project && pip install --no-cache-dir -r requirements.txt && pip check
ARG HOST_UID=1000
ARG HOST_GID=1000
RUN if ! getent group "$HOST_GID" >/dev/null; then groupadd -g "$HOST_GID" ticketrouter; fi \
    && if ! getent passwd "$HOST_UID" >/dev/null; then \
        useradd --create-home --uid "$HOST_UID" --gid "$HOST_GID" ticketrouter; \
    fi

FROM project-deps AS airflow-deps
RUN python -m venv /opt/airflow && /opt/airflow/bin/pip install --no-cache-dir \
    'apache-airflow==3.4.0' \
    --constraint 'https://raw.githubusercontent.com/apache/airflow/constraints-3.4.0/constraints-3.12.txt' \
    && /opt/airflow/bin/pip check

FROM project-deps AS project
COPY app app
COPY pipeline pipeline
COPY prompts prompts
COPY eval eval
COPY tests tests
COPY scripts scripts
CMD ["uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000", "--no-access-log"]

FROM project AS airflow
ENV PATH="/opt/airflow/bin:/opt/project/bin:$PATH"
COPY --from=airflow-deps /opt/airflow /opt/airflow
COPY dags dags
CMD ["/opt/airflow/bin/airflow", "standalone"]
