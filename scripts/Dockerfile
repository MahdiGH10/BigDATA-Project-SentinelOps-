FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt confluent-kafka==2.16.2 && useradd --create-home --uid 1000 app
COPY simulator ./simulator
USER app
ENTRYPOINT ["python", "-m", "simulator"]
