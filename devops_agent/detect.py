"""Project introspection: work out what a repository is and how to build/test it."""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import List, Optional


@dataclass
class ProjectProfile:
    root: str
    language: str                       # python | node | go | unknown
    version: str                        # runtime version to target
    install: List[List[str]] = field(default_factory=list)
    test: List[str] = field(default_factory=list)
    entrypoint: Optional[str] = None
    port: Optional[int] = None
    has_dockerfile: bool = False


def _exists(root, *names):
    return any(os.path.exists(os.path.join(root, n)) for n in names)


def detect(root: str) -> ProjectProfile:
    root = os.path.abspath(root)
    docker = _exists(root, "Dockerfile")
    if _exists(root, "pyproject.toml", "requirements.txt", "setup.py"):
        install = [["python", "-m", "pip", "install", "-q", "-r", "requirements.txt"]] \
            if _exists(root, "requirements.txt") else []
        if _exists(root, "pyproject.toml", "setup.py"):
            install.append(["python", "-m", "pip", "install", "-q", "-e", "."])
        entry = next((f for f in ("app.py", "main.py", "server.py") if _exists(root, f)), None)
        port = None
        if entry:
            m = re.search(r"port\s*[=:]\s*(\d{2,5})", open(os.path.join(root, entry)).read())
            port = int(m[1]) if m else None
        return ProjectProfile(root, "python", "3.12", install,
                              ["python", "-m", "pytest", "-q", "-rf", "--tb=short"], entry, port, docker)
    if _exists(root, "package.json"):
        pkg = json.load(open(os.path.join(root, "package.json")))
        lock = _exists(root, "package-lock.json")
        return ProjectProfile(root, "node", "20", [["npm", "ci" if lock else "install"]],
                              ["npm", "test", "--silent"], pkg.get("main"), None, docker)
    if _exists(root, "go.mod"):
        return ProjectProfile(root, "go", "1.22", [["go", "mod", "download"]],
                              ["go", "test", "./..."], None, None, docker)
    return ProjectProfile(root, "unknown", "", has_dockerfile=docker)
