FROM node:24-bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends python3 python-is-python3 python3-pytest \
    && apt-get clean && rm -rf /var/lib/apt/lists/*
ENV PYTHONDONTWRITEBYTECODE=1 PYTEST_ADDOPTS="-p no:cacheprovider" HOME=/tmp
WORKDIR /workspace
USER node
