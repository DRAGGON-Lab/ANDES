"""Local ANDES Observatory. Run from the source checkout with Python 3.12."""

from pathlib import Path
import sys

# Foundation validators are standalone scripts and use sibling imports.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
