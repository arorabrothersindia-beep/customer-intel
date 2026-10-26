# Encrypted off-server backups: pg_dump -> restic (AES-256, client-side, deduplicated).
FROM postgres:17

RUN apt-get update \
    && apt-get install -y --no-install-recommends restic curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY backup.sh verify-restore.sh restore.sh scheduler.sh common.sh /usr/local/bin/
RUN chmod 0755 /usr/local/bin/*.sh

ENV RESTIC_CACHE_DIR=/work/cache
CMD ["/usr/local/bin/scheduler.sh"]
