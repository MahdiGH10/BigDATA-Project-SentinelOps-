FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv
RUN useradd --create-home --uid 1000 worker
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY detection.py run.py status.py notify.py notifier.py webhook_sink.py ./
USER worker
CMD ["python", "run.py"]
