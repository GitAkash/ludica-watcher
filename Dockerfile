FROM python:3.12-slim
LABEL authors="akash"

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY ludica_watcher.py .

# Make script executable
RUN chmod +x ludica_watcher.py

# Run script continuously every 5 minutes
CMD ["python3", "-u", "ludica_watcher.py"]
