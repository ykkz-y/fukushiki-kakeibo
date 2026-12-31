"""起動用。python tools/excel_migration 家計簿.xlsm

アプリの一部としてはインストールしないので、置き場所を自分で教えてから読み込む。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from excel_migration.cli import main  # noqa: E402

if __name__ == "__main__":
    # 出力をファイルに送ったときも、文字コードの違いで止まらないようにする
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
