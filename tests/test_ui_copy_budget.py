"""The dashboard must not drift back into paragraphs (2026-12-12, the manager: "so much text everywhere"). Counts
sentences of 9+ words written into the frontend's JSX as visible text (tooltips in title= are allowed: they are behind a
hover). The ceiling only moves down: lower it when a pass removes text, never raise it."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "frontend" / "src"
_TEXT = re.compile(r">\s*([^<>{}]*[A-Za-z][^<>{}]*)\s*<")


def wordy_lines() -> list[tuple[str, str]]:
    out = []
    for f in ROOT.rglob("*.tsx"):
        src = f.read_text(encoding="utf-8")
        for m in _TEXT.finditer(src):
            text = " ".join(m.group(1).split())
            if "=>" in text or "className" in text or text.count("=") > 1:
                continue
            if len(re.findall(r"[A-Za-z’']+", text)) >= 9:
                out.append((f.relative_to(ROOT).as_posix(), text))
    return out


def test_ui_text_stays_short():
    found = wordy_lines()
    assert len(found) <= MAX_WORDY, "new wordy UI text:\n" + "\n".join(f"{f}: {t}" for f, t in found[:40])


MAX_WORDY = 87
