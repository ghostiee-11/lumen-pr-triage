FROM python:3.12-slim

# GitHub CLI, used for all GitHub reads. It authenticates from the GH_TOKEN secret.
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates gnupg \
 && curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg -o /usr/share/keyrings/githubcli-archive-keyring.gpg \
 && echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" > /etc/apt/sources.list.d/github-cli.list \
 && apt-get update && apt-get install -y --no-install-recommends gh \
 && rm -rf /var/lib/apt/lists/*

RUN useradd -m -u 1000 user
USER user
WORKDIR /home/user/app

COPY --chown=user requirements.txt .
RUN pip install --no-cache-dir --user -r requirements.txt
ENV PATH="/home/user/.local/bin:$PATH"

COPY --chown=user app.py data.py ./

# Render sets PORT; fall back to 7860 elsewhere. /liveness is the health check and keep-awake target.
EXPOSE 7860
CMD panel serve app.py --address 0.0.0.0 --port ${PORT:-7860} --allow-websocket-origin "*" --index app --liveness
