FROM python:3.12-slim

WORKDIR /app
COPY requirements-server.txt .
RUN pip install --no-cache-dir -r requirements-server.txt

COPY server.py .

ENV PORT=8765
ENV TERMCHAT_NO_TLS=1
EXPOSE 8765

CMD ["python", "server.py"]
