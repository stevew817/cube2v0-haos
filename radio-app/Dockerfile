FROM alpine:3.22
RUN apk add --no-cache dbus python3
LABEL org.opencontainers.image.source=https://github.com/stevew817/cube2v0-haos
COPY server.py index.html /app/
CMD ["python3", "-u", "/app/server.py"]
