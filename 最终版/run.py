"""从固定输入生成校园路网、搜索记录、独立验证、报告和离线网页。"""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main():
    if not (3, 9) <= sys.version_info[:2] <= (3, 12):
        raise SystemExit("请使用 Python 3.9 至 3.12 运行。")
    env = ROOT / ".venv"
    python = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not python.exists():
        subprocess.check_call([sys.executable, "-m", "venv", str(env)])
    subprocess.check_call(
        [str(python), "-m", "pip", "install", "-r", str(ROOT / "requirements.txt")]
    )
    for script in ["vns.py", "publish.py"]:
        subprocess.check_call([str(python), str(ROOT / script)], cwd=ROOT)
    print("已生成", ROOT / "output")


if __name__ == "__main__":
    main()
