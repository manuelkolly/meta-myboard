"""pytest: das Paket idu2mvb (Ordner darueber) importierbar machen.

Die Tests laufen ohne Geraet und ohne MariaDB; was beides nachbildet,
steht in hilfen.py. Tests, die Linux-Module brauchen (pwd, fcntl,
AF_UNIX), werden anderswo uebersprungen.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(
    __file__))))
