# Playwright's own image ships matching browser binaries + OS deps pre-installed,
# which avoids the usual headless-Chromium dependency pain in a minimal base image.
# Keep this tag's Playwright version within the range pinned in requirements.txt.
FROM mcr.microsoft.com/playwright/python:v1.61.0-jammy

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY publisher/ publisher/
COPY config/ config/
COPY articles/ articles/

# `login` needs a real, visible browser window and a human -- it cannot run in this
# container. Run `python -m publisher.app login` on the host first, then mount the
# resulting storage_state.json (default: ~/.medium_publisher/storage_state.json) into
# the container at the same path via -v, e.g.:
#   docker run -v ~/.medium_publisher:/root/.medium_publisher \
#              -v $(pwd)/articles:/app/articles \
#              -v $(pwd)/logs:/app/logs \
#              -v $(pwd)/screenshots:/app/screenshots \
#              medium-publisher publish articles/article.md
VOLUME ["/app/articles", "/app/logs", "/app/screenshots"]

ENTRYPOINT ["python", "-m", "publisher.app"]
CMD ["--help"]
