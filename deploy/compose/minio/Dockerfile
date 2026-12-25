# MinIO for a machine that cannot pull it: MinIO stopped serving its images anonymously
# (Docker Hub repository removed, quay.io answers 401, dl.min.io answers 410). Boxes that
# pulled quay.io/minio/minio:RELEASE.2025-04-22T22-12-26Z before keep using their cached
# copy; CI and fresh machines build this instead and set
#   MINIO_IMAGE=prism-minio:RELEASE.2025-04-22T22-12-26Z
# It takes the SAME release (commit 0d7408fc, 22 Apr 2025) from Bitnami's frozen copy and
# starts it the way the quay image does: `minio` as the entrypoint, the compose `command`
# (server /data --console-address :9001) as its arguments, `mc` for the healthcheck.
FROM bitnamilegacy/minio:2025.4.22 AS bitnami

FROM debian:12-slim
COPY --from=bitnami /opt/bitnami/minio/bin/minio /usr/bin/minio
COPY --from=bitnami /opt/bitnami/minio-client/bin/mc /usr/bin/mc
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/* && mkdir -p /data
EXPOSE 9000 9001
ENTRYPOINT ["minio"]
