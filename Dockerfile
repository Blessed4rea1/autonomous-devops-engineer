FROM python:3.12-slim
RUN useradd --create-home --uid 10001 agent
WORKDIR /opt/agent
COPY pyproject.toml README.md ./
COPY devops_agent ./devops_agent
RUN pip install --no-cache-dir .
USER agent
ENTRYPOINT ["python", "-m", "devops_agent"]
CMD ["--help"]
