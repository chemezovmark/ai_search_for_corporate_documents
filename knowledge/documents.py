"""Extract stable paragraph references and keep lists and tables with their clause."""
import io
import re
import subprocess
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

MAX_SIZE = 8 * 1024 * 1024
NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def paragraphs(name, data):
    suffix = Path(name).suffix.lower()
    if len(data) > MAX_SIZE:
        raise ValueError("Максимальный размер файла — 8 МБ.")
    if suffix in (".jpg",".jpeg",".png"):
        if not (data.startswith(b"\x89PNG\r\n\x1a\n") or data.startswith(b"\xff\xd8\xff")):
            raise ValueError("Не удалось прочитать изображение.")
        return []
    if suffix == ".txt":
        return data.decode("utf-8-sig").splitlines()
    if suffix == ".pdf":
        result = subprocess.run(["pdftotext", "-layout", "-", "-"], input=data,
                                capture_output=True, timeout=30)
        if result.returncode:
            raise ValueError("Не удалось прочитать PDF.")
        return result.stdout.decode().splitlines()
    if suffix != ".docx":
        raise ValueError("Поддерживаются DOCX, PDF, TXT, JPEG и PNG.")
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        if z.getinfo("word/document.xml").file_size > 32 * 1024 * 1024:
            raise ValueError("Слишком большой документ.")
        body = ET.fromstring(z.read("word/document.xml")).find(NS + "body")
    rows = []
    for node in body:
        if node.tag == NS + "tbl":
            for row in node.findall(NS + "tr"):
                cells = [" ".join(t.text or "" for t in cell.iter(NS + "t"))
                         for cell in row.findall(NS + "tc")]
                rows.append(" | ".join(cells))
        else:
            rows.append("".join(t.text or "" for t in node.iter(NS + "t")))
    return rows


def clauses(name, data):
    result = []
    heading = ""
    numbered = False
    for i, raw in enumerate(paragraphs(name, data), 1):
        line = raw.strip()
        if not line:
            continue
        # A numbered cell in a flattened table is a row label. Its other
        # cells contain searchable values, even when the number is "10.".
        if re.match(r"^\d+[.)]?\s*\|", line):
            result.append(dict(ref=f"абз. {i}", heading=heading, quote=line))
            numbered = False
            continue
        match = re.match(r"^(\d+(?:\.\d+)*)(?:\.\s*|\s+)(?=\D)", line)
        if match and "." not in match[1]:
            heading = line
            numbered = False
        elif match:
            numbered = True
            result.append(dict(ref="п. " + match[1], heading=heading, quote=line))
        elif numbered:
            result[-1]["quote"] += "\n" + line
        else:
            result.append(dict(ref=f"абз. {i}", heading=heading, quote=line))
    return result
