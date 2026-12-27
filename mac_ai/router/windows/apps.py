"""App 清單與身分（osapi.apps 的 Windows 實作）：開始功能表（shell:AppsFolder）的名稱、AUMID、執行檔。
AUMID 與執行檔只留在這一層，路由只看標準名稱。"""
import re
from dataclasses import dataclass
from typing import Dict, List, Optional

from mac_ai.router.text.lexicon import WINDOWS_APPS, _compact
from mac_ai.router.windows import front

# 開始功能表裡不是 App 的項目：解除安裝、說明文件、網頁捷徑
_JUNK_NAME_RE = re.compile(r"解除安裝|移除|說明|手冊|讀我|網站|文件$|uninstall|\bhelp\b|\bmanuals?\b|\breadme\b|release notes|documentation|\bwebsite\b|\bdocs\b", re.I)
_JUNK_TARGET_RE = re.compile(r"\.(?:html?|url|txt|pdf|chm|rtf|md|ini|cfg)$|^https?:", re.I)


@dataclass(frozen=True)
class StartItem:
    name: str  # 開始功能表顯示的名稱
    aumid: str
    target: str  # 捷徑指向的執行檔；商店 App 是空字串


_items: Dict[str, StartItem] = {}  # 標準名稱 → 開始功能表項目（最近一次成功的掃描）


def _read_start_menu() -> List[StartItem]:
    with front.com(sta=True):
        from comtypes.client import CreateObject
        folder = CreateObject("Shell.Application", dynamic=True).NameSpace("shell:AppsFolder")
        found = [StartItem(i.Name or "", i.Path or "", i.ExtendedProperty("System.Link.TargetParsingPath") or "") for i in folder.Items()]
        del folder
        return found


def _canonical() -> Dict[str, str]:
    """開始功能表名稱（compact）→ 詞庫的標準名稱"""
    return {_compact(s): name for name, w in WINDOWS_APPS.items() if w is not None for s in w.get("start", [name])}


def index_items(items: List[StartItem]) -> Dict[str, StartItem]:
    """去掉雜項、把詞庫有的換成標準名稱 → {標準名稱: 項目}；同名取第一個"""
    known, out = _canonical(), {}
    for item in items:
        if not item.name or not item.aumid or _JUNK_NAME_RE.search(item.name) or _JUNK_TARGET_RE.search(item.target or item.aumid):
            continue
        out.setdefault(known.get(_compact(item.name), item.name), item)
    return out


def scan_installed() -> Optional[Dict[str, str]]:
    """列出開始功能表的 App → {compact 名稱: 標準名稱}（實測 432 筆、約 0.7 秒）。查詢失敗回 None，保留上次的結果"""
    global _items
    try:
        items = index_items(_read_start_menu())
    except (OSError, ImportError, front.COMError):
        return None
    if not items:
        return None
    _items = items
    front.learn_names({item.target: name for name, item in items.items() if item.target})
    index: Dict[str, str] = {}
    for name, item in items.items():
        for label in (name, item.name):
            index.setdefault(_compact(label), name)
    return index
