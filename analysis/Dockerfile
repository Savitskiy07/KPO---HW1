FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DATA_DIR=/data
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd --create-home app && mkdir /data && chown app:app /data
COPY common ./common
COPY analysis ./analysis
USER app
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "analysis.main:app", "--host", "0.0.0.0", "--port", "8000"]
