# -*- coding: utf-8 -*-
"""
Serveur de developpement, sans Azure : meme API que function_app.py, stockage
sur disque, une file d'execution en memoire (un traitement a la fois).

    python backend/serveur_local.py [--port 7071] [--statique webpart/harnais]

Utilisateur fixe "developpeur@local" ; NE PAS exposer ce serveur sur un reseau.
Pour la reprise IA sans cle : GEOCODAGE_IA_FOURNISSEUR=simulation.
"""

import argparse
import mimetypes
import os
import queue
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import api  # noqa: E402
from traitements import Service, StockageLocal  # noqa: E402

FILE = queue.Queue()


def travailleur(service):
    while True:
        tid = FILE.get()
        try:
            service.executer(tid)
        except Exception:
            traceback.print_exc()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=7071)
    ap.add_argument("--hote", default="127.0.0.1")
    ap.add_argument("--donnees", default=os.environ.get("GEOCODAGE_DOSSIER_LOCAL", "donnees_locales"))
    ap.add_argument("--statique", default=None, help="dossier servi a la racine (harnais de la web part)")
    a = ap.parse_args()
    service = Service(StockageLocal(a.donnees))
    threading.Thread(target=travailleur, args=(service,), daemon=True).start()
    statique = Path(a.statique).resolve() if a.statique else None

    class Gestion(BaseHTTPRequestHandler):
        def _cors(self):
            origine = self.headers.get("Origin", "")
            if origine.startswith(("http://localhost", "https://localhost", "http://127.0.0.1")):
                self.send_header("Access-Control-Allow-Origin", origine)
                self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Nom-Fichier, X-Options, Authorization")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
                self.send_header("Access-Control-Expose-Headers", "Content-Disposition")

        def do_OPTIONS(self):
            self.send_response(204)
            self._cors()
            self.end_headers()

        def _api(self, methode):
            n = int(self.headers.get("Content-Length") or 0)
            corps = self.rfile.read(n) if n else b""
            statut, en_tetes, donnees = api.traiter(service, methode, self.path.split("?")[0], dict(self.headers),
                                                    corps, "developpeur@local", FILE.put)
            self.send_response(statut)
            for k, v in en_tetes.items():
                self.send_header(k, v)
            self._cors()
            self.send_header("Content-Length", str(len(donnees)))
            self.end_headers()
            self.wfile.write(donnees)

        def do_GET(self):
            if self.path.startswith("/api/"):
                return self._api("GET")
            if not statique:
                return self.send_error(404)
            rel = self.path.split("?")[0].lstrip("/") or "index.html"
            f = (statique / rel).resolve()
            if statique not in f.parents and f != statique or not f.is_file():
                return self.send_error(404)
            self.send_response(200)
            self.send_header("Content-Type", mimetypes.guess_type(f.name)[0] or "application/octet-stream")
            self.end_headers()
            self.wfile.write(f.read_bytes())

        def do_POST(self):
            self._api("POST")

        def do_DELETE(self):
            self._api("DELETE")

        def log_message(self, fmt, *args):
            sys.stderr.write("[serveur] " + fmt % args + "\n")

    print(f"API de geocodage (developpement) : http://{a.hote}:{a.port}/api/traitements", flush=True)
    ThreadingHTTPServer((a.hote, a.port), Gestion).serve_forever()


if __name__ == "__main__":
    main()
