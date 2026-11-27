"""Вспомогательный скрипт: конвертирует Markdown-документ в PDF через Chrome (headless).
Нужен, чтобы доказать, что агент читает PDF.  python tools/md_to_pdf.py docs/requirements.md docs/requirements.pdf"""
import shutil, subprocess, sys, tempfile
from pathlib import Path
import markdown

CSS = """body{font-family:'Segoe UI',Arial,sans-serif;font-size:11pt;margin:18mm}
table{border-collapse:collapse;width:100%;margin:8px 0}td,th{border:1px solid #888;padding:4px;vertical-align:top}
code,pre{font-family:Consolas,monospace;font-size:9pt;white-space:pre-wrap}"""

def chrome():
    for c in [r"C:\Program Files\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
              shutil.which("chrome"), shutil.which("google-chrome"), shutil.which("chromium")]:
        if c and Path(c).exists():
            return c
    sys.exit("Chrome не найден")

src, dst = Path(sys.argv[1]), Path(sys.argv[2]).resolve()
html = markdown.markdown(src.read_text(encoding="utf-8"), extensions=["tables", "fenced_code"])
with tempfile.TemporaryDirectory() as td:
    h = Path(td) / "doc.html"
    h.write_text(f"<html><head><meta charset='utf-8'><style>{CSS}</style></head><body>{html}</body></html>", encoding="utf-8")
    subprocess.run([chrome(), "--headless=new", "--disable-gpu", "--no-pdf-header-footer",
                    f"--print-to-pdf={dst}", h.as_uri()], check=True, capture_output=True, timeout=120)
print("PDF:", dst)
