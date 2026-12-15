"""Generate deployment assets (Dockerfile, CI workflow, compose file) from a profile."""
from __future__ import annotations

import os

from .detect import ProjectProfile


def dockerfile(p: ProjectProfile) -> str:
    if p.language == "python":
        cmd = f'["python", "{p.entrypoint}"]' if p.entrypoint else '["python", "-m", "pytest", "-q"]'
        health = (f'HEALTHCHECK --interval=30s --timeout=3s CMD python -c '
                  f'"import urllib.request; urllib.request.urlopen(\'http://127.0.0.1:{p.port}/\', timeout=2)"\n'
                  if p.port else "")
        has_req = os.path.exists(os.path.join(p.root, "requirements.txt"))
        # /install always exists, so the COPY below works even for dependency-free projects
        deps = ("COPY requirements.txt ./\n"
                "RUN mkdir -p /install && pip install --no-cache-dir --prefix=/install -r requirements.txt"
                if has_req else
                "COPY . .\n"
                "RUN mkdir -p /install && pip install --no-cache-dir --prefix=/install .")
        return f"""# syntax=docker/dockerfile:1
# --- build stage: install dependencies into an isolated prefix ---
FROM python:{p.version}-slim AS build
WORKDIR /app
{deps}
# --- runtime stage: small, non-root ---
FROM python:{p.version}-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN useradd --create-home --uid 10001 app
WORKDIR /app
COPY --from=build /install /usr/local
COPY --chown=app:app . .
USER app
{f"EXPOSE {p.port}" if p.port else ""}
{health}CMD {cmd}
"""
    if p.language == "node":
        return f"""FROM node:{p.version}-alpine AS build
WORKDIR /app
COPY package*.json ./
RUN npm ci --omit=dev
FROM node:{p.version}-alpine
WORKDIR /app
COPY --from=build /app/node_modules ./node_modules
COPY . .
USER node
CMD ["node", "{p.entrypoint or 'index.js'}"]
"""
    if p.language == "go":
        return f"""FROM golang:{p.version} AS build
WORKDIR /src
COPY . .
RUN CGO_ENABLED=0 go build -o /out/app ./...
FROM gcr.io/distroless/static
COPY --from=build /out/app /app
USER nonroot
ENTRYPOINT ["/app"]
"""
    raise ValueError(f"cannot generate Dockerfile for language {p.language!r}")


def github_actions(p: ProjectProfile, image: str = "ghcr.io/OWNER/APP") -> str:
    setup = {
        "python": f"""      - uses: actions/setup-python@v7
        with:
          python-version: "{p.version}"
          cache: pip""",
        "node": f"""      - uses: actions/setup-node@v7
        with:
          node-version: "{p.version}"
          cache: npm""",
        "go": f"""      - uses: actions/setup-go@v7
        with:
          go-version: "{p.version}\"""",
    }[p.language]
    install = "\n".join(f"      - run: {' '.join(c)}" for c in p.install)
    return f"""name: ci-cd
on:
  push:
    branches: [main]
  pull_request:
permissions:
  contents: read
  packages: write
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
{setup}
{install}
      - run: {' '.join(p.test)}
  build-and-push:
    needs: test
    if: github.ref == 'refs/heads/main'
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
      - uses: docker/setup-buildx-action@v4
      - uses: docker/login-action@v4
        with:
          registry: ghcr.io
          username: ${{{{ github.actor }}}}
          password: ${{{{ secrets.GITHUB_TOKEN }}}}
      - uses: docker/build-push-action@v7
        with:
          push: true
          tags: {image}:${{{{ github.sha }}}},{image}:latest
          cache-from: type=gha
          cache-to: type=gha,mode=max
"""


def compose(p: ProjectProfile, name: str = "app") -> str:
    """docker-compose for local runs, with restart policy and a memory cap."""
    ports = f"\n    ports:\n      - \"{p.port}:{p.port}\"" if p.port else ""
    return f"""services:
  {name}:
    build: .
    restart: unless-stopped{ports}
    deploy:
      resources:
        limits:
          memory: 512M
"""


def dockerignore(p: ProjectProfile) -> str:
    """Keep secrets, VCS data and build junk out of the image and the build context."""
    common = [".git", ".github", "**/__pycache__", "*.pyc", ".pytest_cache", ".venv", "venv",
              ".env", "*.env", "*.pem", "*.key", "deploy/", "Dockerfile", "docker-compose.yml"]
    extra = {"node": ["node_modules", "npm-debug.log"], "go": ["bin/"]}.get(p.language, [])
    return "\n".join(common + extra) + "\n"
