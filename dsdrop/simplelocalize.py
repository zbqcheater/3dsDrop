import json
import locale
import os
import sys
from pathlib import Path

"""
A simple way to localize the tool.
"""


def localizeToDict(path):
    with open(path, encoding="utf-8") as file:
        return json.load(file)


def _i18n_dir() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS) / "dsdrop" / "internationalization"  # type: ignore[attr-defined]
    return Path(__file__).resolve().parent / "internationalization"


def setupLocalization():
    # locale.getdefaultlocale() was removed in Python 3.15.
    lang = locale.getlocale()[0] or os.environ.get("LANG", "en_US").split(".")[0]
    base = _i18n_dir()
    candidate = base / f"{lang}.json"
    if candidate.is_file():
        return localizeToDict(candidate)
    return localizeToDict(base / "en.json")
