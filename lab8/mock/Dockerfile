FROM python:3.12-slim
WORKDIR /mock
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY telegram_mock.py .
EXPOSE 8000
# Single worker: the mock keeps its state (chats, updates, sent messages) in memory.
CMD ["uvicorn", "telegram_mock:app", "--host", "0.0.0.0", "--port", "8000", "--log-level", "warning"]
