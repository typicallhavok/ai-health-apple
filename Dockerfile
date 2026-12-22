FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY *.py queries.sql ./
COPY static static
COPY templates templates
RUN useradd -m app && chown -R app /app
USER app
EXPOSE 8000
CMD ["python", "main.py"]
