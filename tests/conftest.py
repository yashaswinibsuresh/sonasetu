import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("SONASETU_DATA", tempfile.mkdtemp(prefix="sonasetu-test-"))
