FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
WORKDIR /srv
COPY scripts/requirements.txt scripts/requirements-ml.txt ./
COPY ml/requirements.txt ./shadow-requirements.txt
RUN pip install --no-cache-dir -r shadow-requirements.txt
COPY scripts/evaluate_auth_ml.py .
COPY scripts/simulator ./simulator
COPY ml/shadow.py .
RUN python -c 'import joblib; from evaluate_auth_ml import TRAIN, VALIDATE, fit_model, runs; joblib.dump(fit_model(list(runs(TRAIN)), list(runs(VALIDATE))), "model.joblib")'
USER 1000:1000
CMD ["python", "shadow.py"]
