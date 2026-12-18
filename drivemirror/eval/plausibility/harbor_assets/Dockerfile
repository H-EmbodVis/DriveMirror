FROM python:3.12-slim-bookworm
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl ripgrep \
 && rm -rf /var/lib/apt/lists/*
ENV PYTHONPATH=/workspace/project PYTHONDONTWRITEBYTECODE=1 TMPDIR=/workspace/scratch XDG_CACHE_HOME=/workspace/.cache CUDA_VISIBLE_DEVICES="" NVIDIA_VISIBLE_DEVICES=void
COPY workspace/ /workspace/
RUN mkdir -p /workspace/output /workspace/scratch /workspace/.cache \
 && chmod -R a-w /workspace/input /workspace/project \
 && chmod -R a+rwX /workspace/output /workspace/scratch /workspace/.cache
WORKDIR /workspace
CMD ["/bin/bash"]
