"""Entry point for `streamlit run streamlit_app.py` (also the default file name on Streamlit hosting)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from budget_rag.webapp import main  # noqa: E402  (needs the path above)

main()
