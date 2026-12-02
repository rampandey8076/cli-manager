"""TermChat client - Day 1. Run: python client.py <host> <port> <name>"""
import asyncio
import json
import sys

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

HELP = "Commands: /users  list online users | /help | /quit"


async def receive(ws):
    async for raw in ws:
        d = json.loads(raw)
        t = d.get("type")
        if t == "chat":
            print(f"\r[{d['name']}] {d['text']}")
        elif t == "system":
            print(f"\r* {d['text']}")
        elif t == "users":
            print("\rOnline: " + ", ".join(d["users"]))
        elif t == "error":
            print(f"\r! {d['text']}")


async def send_loop(ws):
    while True:
        line = await asyncio.to_thread(input)       # works on Windows/Mac/Linux
        line = line.strip()
        if line == "/quit":
            return
        if line == "/help":
            print(HELP)
        elif line == "/users":
            await ws.send(json.dumps({"type": "users"}))
        elif line:
            await ws.send(json.dumps({"type": "chat", "text": line}))


async def main():
    host = sys.argv[1] if len(sys.argv) > 1 else "localhost"
    port = sys.argv[2] if len(sys.argv) > 2 else "8765"
    name = sys.argv[3] if len(sys.argv) > 3 else input("Your name: ")
    try:
        async with connect(f"ws://{host}:{port}") as ws:
            await ws.send(json.dumps({"type": "join", "name": name}))
            print(HELP)
            r = asyncio.create_task(receive(ws))
            s = asyncio.create_task(send_loop(ws))
            await asyncio.wait({r, s}, return_when=asyncio.FIRST_COMPLETED)
            r.cancel(); s.cancel()
    except (ConnectionClosed, OSError) as e:
        print(f"Could not stay connected: {e}")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, EOFError):
        print("\nBye!")
