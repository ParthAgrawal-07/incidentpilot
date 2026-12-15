"""Remove the previous mutmut workspace so a mutation run always starts from the current code.

mutmut 3 caches mutants and results in ./mutants; a stale cache can report old survivors.
"""

from __future__ import annotations

import shutil
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parents[1] / "mutants"


def main() -> None:
    if WORKSPACE.is_dir():
        shutil.rmtree(WORKSPACE)


if __name__ == "__main__":
    main()
