"""Start StabilizeCode locally:  python serve.py  ->  http://127.0.0.1:8000"""
import threading
import webbrowser

import uvicorn

HOST, PORT = "127.0.0.1", 8000   # local only: never exposed to the network

if __name__ == "__main__":
    threading.Timer(1.2, lambda: webbrowser.open(f"http://{HOST}:{PORT}")).start()
    uvicorn.run("webapp.server:app", host=HOST, port=PORT, log_level="warning")
