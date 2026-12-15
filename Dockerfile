FROM mcr.microsoft.com/playwright/python:v1.66.0-noble
WORKDIR /app
COPY . .
ENV PYTHONUNBUFFERED=1
CMD ["python", "server.py"]
