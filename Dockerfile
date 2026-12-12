# One image: the devtest UI, which starts one mitmdump per profile (spec §2).
# Build and run with `docker compose up --build`; see README.md.

FROM python:3.12-slim-bookworm AS build
RUN pip install --no-cache-dir --root-user-action=ignore uv==0.12.17
ENV UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1 UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY src ./src
RUN uv sync --locked --no-dev --no-editable

FROM python:3.12-slim-bookworm
# The UI runs as this user; files it writes under /data belong to UID 1000.
RUN useradd --create-home --uid 1000 devtest && install -d -o devtest /data
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH DEVTEST_DATA=/data PYTHONUNBUFFERED=1
USER devtest
WORKDIR /data
VOLUME /data
EXPOSE 8000 18000-18099
# Inside the container the UI and the proxy ports listen on all addresses; publish them on
# 127.0.0.1 only (compose.yaml does). Run with an init (`init: true`, `docker run --init`) so
# that stopped mitmdump processes are reaped.
ENTRYPOINT ["devtest"]
CMD ["ui", "--host", "0.0.0.0", "--listen-host", "0.0.0.0"]
