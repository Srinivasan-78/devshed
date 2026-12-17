# syntax=docker/dockerfile:1
# Build from repository root:
#   docker build -f ci-cost-optimizer/Dockerfile -t ci-cost-rs .

FROM rust:1.84-slim AS builder
WORKDIR /src

COPY Cargo.toml Cargo.lock ./
COPY ci-cost-optimizer/rust ci-cost-optimizer/rust
COPY doc2md-action/rust/Cargo.toml doc2md-action/rust/Cargo.toml
COPY minecraft-server-gitops/rust/Cargo.toml minecraft-server-gitops/rust/Cargo.toml
COPY self-healing-deployment/rust/Cargo.toml self-healing-deployment/rust/Cargo.toml

# Create minimal stub main files for sibling workspace members so Cargo resolves the workspace cleanly.
RUN for pkg in doc2md-action minecraft-server-gitops self-healing-deployment; do \
      mkdir -p "$pkg/rust/src" && printf 'fn main() {}\n' > "$pkg/rust/src/main.rs"; \
    done && \
    cargo build --release --locked -p ci-cost-rs && \
    strip target/release/ci-cost-rs

FROM debian:bookworm-slim AS runtime
RUN useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin appuser
COPY --from=builder /src/target/release/ci-cost-rs /usr/local/bin/ci-cost-rs

USER appuser
WORKDIR /workspace

ENTRYPOINT ["ci-cost-rs"]
CMD ["--help"]
