FROM mcr.microsoft.com/playwright/python:v1.66.0-noble
WORKDIR /app
# the image ships the browsers; the Python package must match their version
RUN python3 -m pip install --no-cache-dir --break-system-packages playwright==1.66.0
COPY . .
ENV PYTHONUNBUFFERED=1
CMD ["python3", "server.py"]
