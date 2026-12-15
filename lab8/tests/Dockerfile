FROM python:3.12-slim
WORKDIR /lab8
RUN pip install --no-cache-dir pytest==8.4.2 requests==2.32.5 jsonschema==4.25.1 pyyaml==6.0.3
COPY contract ./contract
COPY tests ./tests
CMD ["python", "-m", "pytest", "tests", "-v"]
