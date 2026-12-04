#!/usr/bin/env python3
"""Audit typeable Hanzi, not HSK compliance. Inputs are supplied locally; never uploaded.

Example: python deploy/audit_hsk_pinyin.py recognition.tsv writing.tsv vocabulary.tsv
Expected columns: examLevelId/word (characters); sort/word (vocabulary).
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KEYS = ROOT / "app/static/js/essay-pinyin-data.js"
RECOGNITION = (246, 125, 284, 441, 431)
WRITING = (0, 100, 150, 150, 150)
CUMULATIVE_WORDS = (300, 500, 1000, 2000, 3600)
HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U000323af]")


def read_rows(path: Path):
    print(path.name, hashlib.sha256(path.read_bytes()).hexdigest())
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream, delimiter="\t"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("recognition", "writing", "vocabulary"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    index = set("".join(re.findall(r'^\s+"[a-z]+": "([^"]+)"', KEYS.read_text(), re.M)))
    if not index:
        raise SystemExit("Pinyin index unavailable")
    rec, write, words = (read_rows(path) for path in (args.recognition, args.writing, args.vocabulary))
    print("Level | Recognition (new) | Writing (new) | Vocabulary rows (cumulative) | Untypeable Hanzi")
    any_missing = False
    prior_rec, prior_write = set(), set()
    for level, (r_total, w_total, v_total) in enumerate(zip(RECOGNITION, WRITING, CUMULATIVE_WORDS), 1):
        key = f"HSK{level}"
        r = {row["word"] for row in rec if row["examLevelId"] == key}
        w = {row["word"] for row in write if row["examLevelId"] == key}
        selected = [row for row in words if 0 < int(row["sort"]) <= v_total]
        if len(r) != r_total or len(w) != w_total or {int(row["sort"]) for row in selected} != set(range(1, v_total + 1)) or len(selected) != v_total:
            raise SystemExit(f"{key}: unexpected counts; do not claim coverage against this edition")
        if any(HAN.fullmatch(char) is None for char in r | w):
            raise SystemExit(f"{key}: malformed character data")
        if any(HAN.search(row["word"]) is None for row in selected):
            raise SystemExit(f"{key}: malformed vocabulary data")
        if prior_rec & r or prior_write & w:
            raise SystemExit(f"{key}: repeated characters between levels")
        prior_rec |= r
        prior_write |= w
        vocab_chars = {char for row in selected for char in HAN.findall(row["word"])}
        missing = (prior_rec | prior_write | vocab_chars) - index
        print(f"{key} | {len(r)} | {len(w)} | {len(selected)} | {''.join(sorted(missing)) or 'none'}")
        any_missing |= bool(missing)
    return int(any_missing)


if __name__ == "__main__":
    raise SystemExit(main())
