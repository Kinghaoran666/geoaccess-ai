# -*- coding: utf-8 -*-
"""注释占比统计（临时脚本）：同时统计 # 注释与 docstring，供源代码评分自查。"""
import io
import os
import re
import tokenize

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = ["app.py", "core/analysis.py", "core/agent.py", "core/nlu.py", "core/geo.py",
      "core/store.py", "core/llm.py", "core/external.py", "serve.py"]


def py_stats(path):
    src = open(path, encoding="utf-8").read().splitlines()
    total = len([l for l in src if l.strip()])
    doc = set()
    with open(path, "rb") as fh:
        for tok in tokenize.tokenize(fh.readline):
            if tok.type == tokenize.STRING and tok.line.strip()[:3] in ('"""', "'''"):
                for ln in range(tok.start[0], tok.end[0] + 1):
                    doc.add(ln)
    sharp = len([i for i, l in enumerate(src, 1) if l.strip().startswith("#")])
    return total, sharp + len(doc), sharp


def js_stats(path):
    src = open(path, encoding="utf-8").read().splitlines()
    total = len([l for l in src if l.strip()])
    com = len([l for l in src if l.strip().startswith(("//", "/*", "*"))])
    return total, com, com


def css_stats(path):
    src = open(path, encoding="utf-8").read()
    total = len([l for l in src.splitlines() if l.strip()])
    com = 0
    for m in re.finditer(r"/\*.*?\*/", src, re.S):
        com += len([l for l in m.group(0).splitlines() if l.strip()])
    return total, com, com


def html_stats(path):
    src = open(path, encoding="utf-8").read()
    total = len([l for l in src.splitlines() if l.strip()])
    com = 0
    for m in re.finditer(r"<!--.*?-->", src, re.S):
        com += len([l for l in m.group(0).splitlines() if l.strip()])
    return total, com, com


T_ALL = C_ALL = S_ALL = 0
for rel in PY:
    p = os.path.join(ROOT, rel)
    t, c, s = py_stats(p)
    T_ALL += t
    C_ALL += c
    S_ALL += s
    print("%-22s code=%5d  comment+doc=%4d  (only # =%4d)  %5.1f%%" % (rel, t, c, s, c / t * 100))

for rel, fn in [("static/js/app.js", js_stats), ("static/css/app.css", css_stats),
                ("templates/index.html", html_stats)]:
    p = os.path.join(ROOT, rel)
    t, c, s = fn(p)
    T_ALL += t
    C_ALL += c
    S_ALL += s
    print("%-22s code=%5d  comment+doc=%4d  %5.1f%%" % (rel, t, c, c / t * 100))

print("-" * 60)
print("TOTAL code=%d comment=%d  = %.1f%%" % (T_ALL, C_ALL, C_ALL / T_ALL * 100))
