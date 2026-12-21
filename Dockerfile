FROM python:3.13-slim

WORKDIR /src
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir . && rm -rf /src

ENV RECKONERR_CONFIG=/config/reckonerr.toml PYTHONUNBUFFERED=1
VOLUME /config
WORKDIR /config
# runs as an ordinary user; give the /config volume to UID 1000 (or set user: in compose)
USER 1000:1000
ENTRYPOINT ["reckonerr"]
CMD ["serve"]
