"""Utilitários dos testes: pasta temporária e isolamento dos arquivos de dados (nada toca em dados reais)."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))


class CasoTemp(unittest.TestCase):
    """Cada teste ganha uma pasta temporária (self.tmp) que some no fim."""

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.tmp = Path(self._td.name)

    def arquivos(self, pasta, nomes, conteudo=None):
        pasta = Path(pasta)
        pasta.mkdir(parents=True, exist_ok=True)
        for n in nomes:
            (pasta / n).write_text(conteudo if conteudo is not None else n * 10, encoding="utf-8")
        return pasta
