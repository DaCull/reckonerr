FROM python:3.13-slim

WORKDIR /src
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir . && rm -rf /src

ENV RECKONERR_CONFIG=/config/reckonerr.toml PYTHONUNBUFFERED=1
VOLUME /config
WORKDIR /config
ENTRYPOINT ["reckonerr"]
CMD ["serve"]
