"""DKG kanallarının HTTP gerçeklemesi (servisler için). Testler dkg.Memory* kullanır."""
import threading
import time

import requests

import dkg


class HttpBroadcast(dkg.BroadcastChannel):
    """board.py servisine yazar/okur. İleride Besu sözleşmesiyle değiştirilecek."""

    def __init__(self, base_url):
        self.url = base_url.rstrip("/")

    def post(self, session, rnd, sender, payload):
        for _ in range(50):
            try:
                requests.post(f"{self.url}/post", timeout=5, json={
                    "session": session, "round": rnd, "sender": sender, "payload": payload})
                return
            except requests.RequestException:
                time.sleep(0.2)
        raise RuntimeError("Bulletin board'a ulaşılamadı")

    def fetch(self, session, rnd):
        try:
            r = requests.get(f"{self.url}/get", timeout=5, params={"session": session, "round": rnd})
            return {int(k): v for k, v in r.json().items()}
        except requests.RequestException:
            return {}


class HttpPrivate(dkg.PrivateChannel):
    """Gönderim: alıcının /dkg/private ucuna POST. Alım: bu süreçteki gelen kutusu."""

    def __init__(self, me, port_of, timeout=30.0):
        self.me, self.port_of, self.timeout = me, port_of, timeout
        self._inbox, self._lock = {}, threading.Lock()

    def deliver(self, session, rnd, sender, payload):
        with self._lock:
            self._inbox.setdefault((session, rnd), {}).setdefault(int(sender), payload)

    def send(self, session, rnd, sender, receiver, payload):
        if receiver == self.me:
            return self.deliver(session, rnd, sender, payload)
        # arka planda gönder: kapalı bir otorite turu bloklamasın
        threading.Thread(target=self._send, daemon=True,
                         args=(session, rnd, sender, receiver, payload)).start()

    def _send(self, session, rnd, sender, receiver, payload):
        end = time.monotonic() + self.timeout
        while time.monotonic() < end:  # karşı servis henüz açılmamış olabilir
            try:
                requests.post(f"http://127.0.0.1:{self.port_of(receiver)}/dkg/private", timeout=5,
                              json={"session": session, "round": rnd, "sender": sender,
                                    "payload": payload})
                return
            except requests.RequestException:
                time.sleep(0.2)

    def fetch(self, session, rnd, receiver):
        with self._lock:
            return dict(self._inbox.get((session, rnd), {}))
