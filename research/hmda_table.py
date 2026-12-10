"""Parse the HMDA lakes portal landing-page GridView (saved HTML) into CSV.

Usage: .venv/bin/python -I research/hmda_table.py <saved index.html>
The portal (lakes.hmda.gov.in) is an ASP.NET WebForms app; the landing page
renders the full lake list in a GridView `gv_showlakes`. Documents (preliminary
notification, FTL plan, buffer-zone map) are served via __doPostBack, i.e. not
directly addressable URLs.
"""
import csv, re, sys
from html.parser import HTMLParser
from pathlib import Path

class T(HTMLParser):
    def __init__(self):
        super().__init__(); self.in_grid=False; self.depth=0; self.rows=[]; self.row=None; self.cell=None; self.links=None
    def handle_starttag(self, tag, a):
        a=dict(a)
        if tag=="table" and a.get("id")=="gv_showlakes": self.in_grid=True; self.depth=0
        if not self.in_grid: return
        if tag=="table": self.depth+=1
        if tag=="tr": self.row=[]; self.links=[]
        if tag in("td","th"): self.cell=""
        if tag=="a" and self.links is not None:
            m=re.search(r"\$(btn_\w+)", a.get("href","")); 
            if m: self.links.append(m.group(1))
    def handle_endtag(self, tag):
        if not self.in_grid: return
        if tag in("td","th") and self.row is not None and self.cell is not None: self.row.append(" ".join(self.cell.split())); self.cell=None
        if tag=="tr" and self.row is not None: self.rows.append((self.row, self.links)); self.row=None
        if tag=="table":
            self.depth-=1
            if self.depth==0: self.in_grid=False
    def handle_data(self, d):
        if self.in_grid and self.cell is not None: self.cell+=d

p=T(); p.feed(Path(sys.argv[1]).read_text(errors="ignore"))
out=Path(__file__).resolve().parent/"outputs"/"hmda_lakes.csv"
with out.open("w",newline="") as f:
    w=csv.writer(f)
    for r,l in p.rows: w.writerow(r+["|".join(l)])
print("rows",len(p.rows)); 
for r,l in p.rows[:4]: print(r,l)
