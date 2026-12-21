FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080 \
    DATA_DIR=/data

WORKDIR /app
COPY app.py planner.py versions.py dashboard.html ./
RUN mkdir -p /data
VOLUME ["/data"]

EXPOSE 8080
CMD ["python", "-u", "app.py"]
