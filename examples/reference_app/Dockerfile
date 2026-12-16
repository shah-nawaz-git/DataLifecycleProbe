FROM python:3.12-slim
WORKDIR /srv
COPY requirements.txt /srv/reference_app/requirements.txt
RUN pip install --no-cache-dir -r /srv/reference_app/requirements.txt
COPY . /srv/reference_app/
CMD ["python", "-m", "uvicorn", "reference_app.main:app", "--host", "0.0.0.0", "--port", "8000"]
