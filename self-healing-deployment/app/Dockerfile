# syntax=docker/dockerfile:1
# Build from the repository root (the Cargo workspace):
#   docker build -f self-healing-deployment/app/Dockerfile -t demo-service .
# Or only export the static Linux binary, to ./out/selfheal-rs:
#   docker build -f self-healing-deployment/app/Dockerfile -o out .

# Alpine links musl statically, so the binary runs on any Linux host of the same CPU
# (Ansible copies it to the targets) and needs no base image.
FROM rust:1.100-alpine AS builder
RUN apk add --no-cache musl-dev
WORKDIR /src

COPY Cargo.toml Cargo.lock ./
COPY ci-cost-optimizer/rust/Cargo.toml ci-cost-optimizer/rust/Cargo.toml
COPY doc2md-action/rust/Cargo.toml doc2md-action/rust/Cargo.toml
COPY minecraft-server-gitops/rust/Cargo.toml minecraft-server-gitops/rust/Cargo.toml
COPY self-healing-deployment/rust self-healing-deployment/rust

# Create minimal stub lib/main files for sibling workspace members so Cargo resolves the workspace cleanly.
RUN for pkg in ci-cost-optimizer doc2md-action minecraft-server-gitops; do \
      mkdir -p "$pkg/rust/src" && printf 'fn main() {}\n' > "$pkg/rust/src/main.rs"; \
    done && \
    cargo build --release --locked -p selfheal-rs && \
    strip target/release/selfheal-rs

FROM scratch
COPY --from=builder /src/target/release/selfheal-rs /selfheal-rs

USER 10001
EXPOSE 8080

# PID 1 ignores SIGTERM unless it installs a handler, which stalls every `docker stop`.
# The service keeps no state, so kill it outright.
STOPSIGNAL SIGKILL

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD ["/selfheal-rs", "validate", "--url", "http://127.0.0.1:8080/health", "--retries", "1", "--timeout", "3"]

ENTRYPOINT ["/selfheal-rs"]
CMD ["serve", "--addr", "0.0.0.0:8080"]
