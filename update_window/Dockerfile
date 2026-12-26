FROM python:3.13-alpine
RUN python3 -m pip install --no-cache-dir --disable-pip-version-check --only-binary=:all: websockets==16.0
COPY updater.py panel.html /opt/
CMD ["python3", "-I", "-B", "-u", "/opt/updater.py"]
