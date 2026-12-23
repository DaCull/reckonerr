FROM python:3.13-slim

WORKDIR /src
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir '.[youtube]' && rm -rf /src

ENV RECKONERR_CONFIG=/config/reckonerr.toml PYTHONUNBUFFERED=1
VOLUME /config
# the API, once there's a key for it (reckonerr keys)
EXPOSE 7980
WORKDIR /config
# time-zone data, so TZ (e.g. TZ=America/Phoenix in compose) sets the local time used in output
RUN [ -d /usr/share/zoneinfo/America ] || (apt-get update && apt-get install -y --no-install-recommends tzdata && rm -rf /var/lib/apt/lists/*)
# runs as an ordinary user; give the /config volume to UID 1000 (or set user: in compose)
USER 1000:1000
ENTRYPOINT ["reckonerr"]
CMD ["serve"]
