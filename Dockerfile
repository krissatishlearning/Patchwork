FROM python:3.11-slim

# Install git (required for cloning repos)
RUN apt-get update && apt-get install -y git && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

RUN mkdir -p logs /tmp/ai-agent-repos

# Environment variable mode (pass secrets via env, not file)
# Override any config.yaml value using env vars (see main.py)

CMD ["python", "main.py", "--config", "config/config.yaml"]
