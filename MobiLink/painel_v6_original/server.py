from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
import threading
import webbrowser

HOST = "127.0.0.1"
PORT = 8000

ROOT = Path(__file__).resolve().parent


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def end_headers(self):
        # Não deixar o browser usar versões antigas do app.js / style.css em cache
        self.send_header("Cache-Control", "no-store")
        super().end_headers()


def main():
    server = ThreadingHTTPServer((HOST, PORT), Handler)

    url = f"http://{HOST}:{PORT}"

    print("Painel de Estação Ferroviária")
    print(f"Servidor iniciado em: {url}")
    print("Pressiona CTRL+C para terminar.")

    threading.Timer(
        1,
        lambda: webbrowser.open(url)
    ).start()

    try:
        server.serve_forever()

    except KeyboardInterrupt:
        print("\nA terminar servidor...")

    finally:
        server.server_close()


if __name__ == "__main__":
    main()
