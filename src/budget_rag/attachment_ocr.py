"""Local Mongolian OCR for the private Shilendans cache. No document text is published."""
import argparse
import hashlib
import io
import json
import os
import re
import subprocess
import time
import zipfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from .portfolio_collection import save


def read_image(image, psm="6"):
    buffer = io.BytesIO()
    image.convert("L").save(buffer, format="PPM")
    result = subprocess.run(["tesseract", "stdin", "stdout", "-l", "mon", "--psm", psm],
                            input=buffer.getvalue(), capture_output=True, check=True, timeout=100,
                            env=dict(os.environ, OMP_THREAD_LIMIT="1"))
    return result.stdout.decode("utf8", errors="replace").strip()


def pages(path):
    import pypdfium2 as pdf
    from PIL import Image, ImageSequence

    if zipfile.is_zipfile(path):
        from openpyxl import load_workbook

        with zipfile.ZipFile(path) as archive:
            if sum(i.file_size for i in archive.infolist()) > 64 * 1024 * 1024:
                raise ValueError("oversize spreadsheet")
            if "xl/workbook.xml" not in archive.namelist():
                raise ValueError("unsupported archive")
        with path.open("rb") as source:
            book = load_workbook(source, data_only=True, read_only=True, keep_links=False)
            try:
                for sheet in book:
                    yield "\n".join(" ".join(str(c) for c in row if c is not None)
                                    for row in sheet.values), None
            finally:
                book.close()
        return
    if path.suffix != ".pdf":
        with Image.open(path) as img:
            for page in ImageSequence.Iterator(img):
                page.thumbnail((2200, 2600))
                yield "", page.copy()
        return
    with pdf.PdfDocument(path) as doc:
        for page in doc:
            text = page.get_textpage().get_text_bounded().strip()
            if len(re.findall("[А-Яа-яӨөҮүЁё]", text)) >= 100 and "�" not in text:
                yield text, None
            else:
                scale = min(3, 2400 / max(page.get_size()))
                yield text, page.render(scale=scale, grayscale=True).to_pil().copy()
            page.close()


def extract(task):
    path, digest, dest = task
    record = {"sha256": digest, "pages": []}
    try:
        for i, (text, image) in enumerate(pages(path), 1):
            method = "sheet" if path.suffix == ".bin" and image is None else "text"
            if image is not None:
                key = hashlib.sha256(image.tobytes() + str(image.size).encode()).hexdigest()
                cached = dest / "pages" / (key + ".txt")
                if not cached.exists():
                    value = read_image(image)
                    tmp = cached.with_suffix(f".{os.getpid()}.tmp")
                    tmp.write_text(value, encoding="utf8")
                    tmp.replace(cached)
                text = cached.read_text(encoding="utf8") or text
                method = "ocr"
            record["pages"].append(dict(page=i, method=method, text=text))
        if not record["pages"]:
            raise ValueError("no pages")
        save(dest / (digest + ".json"), json.dumps(record, ensure_ascii=False).encode())
        return digest, len(record["pages"])
    except Exception as exc:
        return digest, type(exc).__name__


def retry_blank(task):
    """Try sparse layout on pages without any text. Keep prior readings intact."""
    path, digest, dest = task
    storage = dest / (digest + ".json")
    record = json.loads(storage.read_text())
    missing = {p["page"] for p in record["pages"] if p["method"] == "ocr" and not p["text"].strip()}
    if not missing:
        return 0
    recovered = 0
    for i, (_, image) in enumerate(pages(path), 1):
        if i in missing and image is not None:
            text = read_image(image, "11")
            if any(len(w) >= 3 for w in re.findall("[А-Яа-яӨөҮүЁё]+", text)):
                record["pages"][i-1].update(text=text, layout="sparse")
                recovered += 1
        if i == max(missing):
            break
    if recovered:
        save(storage, json.dumps(record, ensure_ascii=False).encode())
    return recovered


def run(raw, workers=4, follow=False, retry=False):
    dest = raw / "p3" / "ocr"
    (dest / "pages").mkdir(exist_ok=True, parents=True)
    manifest = dest / "files.json"
    files = json.loads(manifest.read_text()) if manifest.exists() else {}
    if retry:
        tasks = {}
        for path in (dest.parent / "pdf").iterdir():
            digest = files.get(path.stem, {}).get("sha256")
            if digest and (dest / (digest + ".json")).exists():
                tasks[digest] = (path, digest, dest)
        with ProcessPoolExecutor(workers) as pool:
            print("Recovered pages", sum(pool.map(retry_blank, tasks.values(), chunksize=10)))
        return
    submitted = set()
    with ProcessPoolExecutor(workers) as pool:
        while True:
            tasks = []
            for path in sorted((dest.parent / "pdf").iterdir()):
                if path.suffix not in (".pdf", ".bin"):
                    continue
                stat = path.stat()
                old = files.get(path.stem, {})
                if old.get("stamp") != stat.st_mtime_ns:
                    with path.open("rb") as source:
                        sha = hashlib.file_digest(source, "sha256").hexdigest()
                    files[path.stem] = dict(stamp=stat.st_mtime_ns, sha256=sha)
                sha = files[path.stem]["sha256"]
                if sha not in submitted and not (dest / (sha + ".json")).exists():
                    tasks.append((path, sha, dest))
                    submitted.add(sha)
            save(manifest, json.dumps(files).encode())
            for digest, result in pool.map(extract, tasks):
                print(digest, result, flush=True)
            if not follow or (not tasks and (dest.parent / "download.done").exists()):
                return
            if not tasks:
                time.sleep(8)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("raw", type=Path)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--follow", action="store_true")
    parser.add_argument("--retry-blank", action="store_true")
    args = parser.parse_args()
    run(args.raw, args.workers, args.follow, args.retry_blank)
