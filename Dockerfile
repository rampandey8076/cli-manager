FROM python:3.12-slim

WORKDIR /app
COPY requirements-server.txt .
RUN pip install --no-cache-dir -r requirements-server.txt

COPY server.py db.py ./

ENV PORT=8765
ENV TERMCHAT_NO_TLS=1
ENV TERMCHAT_DATA=/data/termchat_data.json
VOLUME ["/data"]
EXPOSE 8765

CMD ["python", "server.py"]
