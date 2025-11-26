# -*- coding: utf-8 -*-
import re
from pathlib import Path
from pypdf import PdfReader


def extract_text(pdf_path: Path) -> str:
    """Extract all text from a PDF as a single string."""
    reader = PdfReader(str(pdf_path))
    text = ""
    for p in reader.pages:
        page_text = p.extract_text()
        if page_text:
            text += page_text + "\n"
    return text


def split_sentences(text: str) -> list[str]:
    """
    Split Traditional Chinese text into sentences based on punctuation.
    Uses 。！？； as main sentence terminals.
    """
    # normalize spaces
    text = re.sub(r"[ \t]+", " ", text)
    # add split markers after Chinese end punctuations
    text = re.sub(r"([。！？；])", r"\1<SPLIT>", text)
    # merge line breaks
    text = re.sub(r"\s*\n\s*", " ", text)
    # split and clean
    parts = [s.strip() for s in text.split("<SPLIT>") if len(s.strip()) > 0]
    return parts


def chunk_pdf_sentences(pdf_path: Path, out_dir: Path):
    """
    Extract PDF → split into sentences → save EACH sentence as a single .txt file.

    Example filenames for a PDF:
      01.txt, 02.txt, 03.txt, ...

    (We number per-PDF, resetting for each file.)
    """
    out_dir.mkdir(parents=True, exist_ok=True)

    text = extract_text(pdf_path)
    sentences = split_sentences(text)

    # decide padding length based on number of sentences
    total = max(len(sentences), 1)
    pad = len(str(total))  # e.g. 2 digits for 10–99, 3 for 100–999

    for i, sent in enumerate(sentences, start=1):
        filename = f"{i:0{pad}d}.txt"  # e.g. 01.txt, 02.txt, ..., 10.txt
        out_file = out_dir / filename
        out_file.write_text(sent, encoding="utf-8")