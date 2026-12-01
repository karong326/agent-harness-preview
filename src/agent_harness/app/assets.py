"""在源码目录和已安装的软件包中定位已构建的浏览器应用。"""

from pathlib import Path
import re


def built_web_root() -> Path:
    return Path(__file__).resolve().parents[1] / "web" / "dist"


def web_build_ready(root: Path | None = None) -> bool:
    """确认HTML入口及其引用的全部Vite资源存在。"""
    root = root or built_web_root()
    entry = root / "index.html"
    if not entry.is_file():
        return False
    references = set(re.findall(r"/(assets/[A-Za-z0-9._-]+)", entry.read_text(encoding="utf-8")))
    return any(name.endswith(".js") for name in references) and all(
        (root / name).is_file() for name in references
    )
