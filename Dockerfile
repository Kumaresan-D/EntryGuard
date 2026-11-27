FROM python:3.11-slim

# libgl1/libglib2.0-0: runtime deps of opencv-python
RUN apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

ENV PIP_DEFAULT_TIMEOUT=120 PIP_RETRIES=10 PIP_NO_CACHE_DIR=1

COPY requirements.txt .
# CPU-only torch first (inference runs on CPU/OpenVINO) - avoids the multi-GB
# CUDA wheels the default Linux build would pull in via ultralytics.
RUN pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu \
    && pip install -r requirements.txt

COPY . .

# Download yolov8s.pt and export the OpenVINO model once, at build time,
# so config.py picks it up and containers don't re-download on every start.
RUN python -m scripts.export_model

EXPOSE 8000 8501
