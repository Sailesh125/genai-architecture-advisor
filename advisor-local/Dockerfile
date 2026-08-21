# Container for Bedrock AgentCore Runtime (must be linux/arm64 — the CDK
# stack builds it with that platform automatically).
FROM public.ecr.aws/docker/library/python:3.12-slim

WORKDIR /app
COPY requirements-container.txt .
RUN pip install --no-cache-dir -r requirements-container.txt

COPY advisor/ ./advisor/
COPY agentcore_main.py .

# AgentCore contract: HTTP server on :8080 (/invocations, /ping) —
# BedrockAgentCoreApp provides both.
EXPOSE 8080
CMD ["opentelemetry-instrument", "python", "agentcore_main.py"]
