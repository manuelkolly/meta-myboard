"""Meldungen des Dienstes. stdout landet im Journal:
journalctl -u idu2-mvb
"""


def log(msg):
    print(msg, flush=True)
