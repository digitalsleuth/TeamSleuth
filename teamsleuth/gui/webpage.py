"""Builds the self-contained web page of a report from its sections."""

from __future__ import annotations

import re
from collections.abc import Sequence
from html import unescape

from teamsleuth import __appname__
from teamsleuth.render import MESSAGE_LINK, esc

CONTENT_POLICY = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'"
META_RE = re.compile(r"<meta\b[^>]*>", re.I)
APP_LINK_RE = re.compile(rf"<a href='(?P<kind>{MESSAGE_LINK}|reaction:)[^']*' title=(?P<quote>['\"])(?P<title>.*?)(?P=quote)[^>]*>(?P<text>.*?)</a>", re.S)
TAG_RE = re.compile(r"<[^>]+>")
RAW_BLOCK_RE = re.compile(r"<h4 style='color:[^'<>]*'>(?P<title>Raw record|Value)</h4><pre>(?P<text>[^<]+)</pre>\Z")
TRANSCRIPT_RE = re.compile(r"\A(?P<head><h3 style='margin-bottom:0'>[^<]*</h3>(?:<p style='[^'<>]*'>[^<]*</p>)+)(?P<messages><(?:table width=|p align=).*)\Z", re.S)
TRANSCRIPT_TITLE = "Conversation"
FOLD_TAG_RE = re.compile(r"</?(?:details|summary)\b[^>]*>", re.I)
FOLD = "<details class='fold'><summary>{}</summary>{}</details>"
PRINT_NOTE = (
    "<p class='printnote'><b>This printout may be missing raw records and conversations.</b> This browser cannot open "
    "folded sections for printing: open each one before printing, or print from a current version of Edge or Chrome.</p>"
)
STYLE = """
:root{--ink:#1f2330;--dim:#5f6779;--line:#e3e5ee;--soft:#f6f7fb;--brand:#534ab7;--deep:#26215c;--tint:#eeedfe;
--mono:'Cascadia Mono',Consolas,ui-monospace,monospace;color-scheme:light}
body{margin:0;background:#eef0f6;color:var(--ink);font:10.5pt/1.5 'Segoe UI Variable Text','Segoe UI',system-ui,-apple-system,Roboto,Arial,sans-serif;
-webkit-print-color-adjust:exact;print-color-adjust:exact}
header.top{background:linear-gradient(120deg,var(--deep),var(--brand));color:#fff;padding:26px 32px}
header.top .app{font-size:8.5pt;font-weight:600;letter-spacing:.1em;text-transform:uppercase;opacity:.75}
header.top h1{margin:2px 0 6px;font-size:22pt;font-weight:600;line-height:1.25}
header.top p{margin:0;opacity:.88}
.layout{display:flex;align-items:flex-start;gap:24px;padding:24px 32px 8px}
nav{position:sticky;top:16px;flex:0 0 200px;max-height:calc(100vh - 32px);overflow:auto}
nav a{display:block;padding:6px 12px;border-radius:8px;color:var(--dim);text-decoration:none;overflow-wrap:anywhere}
nav a:hover,nav a:focus-visible{background:var(--tint);color:var(--deep)}
main{flex:1;min-width:0}
main>section,main>.card{background:#fff;border:1px solid var(--line);border-radius:14px;box-shadow:0 1px 2px rgba(31,35,48,.05),0 6px 20px rgba(31,35,48,.05);padding:20px 24px;margin:0 0 20px}
main>section{scroll-margin-top:16px}
main>section>h2{margin:0 0 14px;font-size:14pt;font-weight:600;color:var(--deep)}
main>section>h3{margin:22px 0 8px;font-size:11.5pt;font-weight:600}
main>section>ul:not(.warnings){padding-left:20px}
main>section>ul>li{margin:5px 0}
.dim{color:var(--dim)}
.hash{font-family:var(--mono);font-size:8.8pt;color:#3b4257}
.hash{min-width:22ch}
table.data{width:100%;border:1px solid var(--line);border-radius:10px;border-collapse:separate;border-spacing:0}
table.data>tbody>tr>th,table.data>tbody>tr>td{border:0;border-bottom:1px solid var(--line);padding:8px 12px;text-align:left;vertical-align:top;overflow-wrap:break-word}
table.data>tbody>tr>td.path,table.data>tbody>tr>td.hash{overflow-wrap:anywhere}
table.data>tbody>tr:last-child>*{border-bottom:0}
table.data>tbody>tr>th{position:sticky;top:0;z-index:1;background:var(--soft);color:var(--dim);font-size:8.3pt;font-weight:600;letter-spacing:.05em;text-transform:uppercase}
table.data>tbody>tr:first-child>th:first-child{border-top-left-radius:9px}
table.data>tbody>tr:first-child>th:last-child{border-top-right-radius:9px}
table.data>tbody>tr:nth-child(even)>td{background:#fbfbfe}
table.data>tbody>tr:hover>td{background:var(--tint)}
table.data td{font-variant-numeric:tabular-nums}
table.facts>tbody>tr>td:first-child{width:230px;background:var(--soft);color:var(--dim);border-right:1px solid var(--line)}
table.facts b{font-weight:600}
table.facts>tbody>tr>td+td{overflow-wrap:anywhere}
ul.warnings{list-style:none;margin:0;padding:0}
ul.warnings>li{background:#fff7ed;border:1px solid #fcdfb6;border-left:4px solid #d97706;border-radius:8px;padding:10px 14px;margin:8px 0}
ul.warnings b{font-weight:600}
.tag{display:inline-block;border-radius:999px;font-size:.82em;font-weight:600;line-height:1.7;white-space:nowrap}
.state:not(:empty){display:inline-block;border-radius:999px;padding:0 9px;font-size:8.5pt;font-weight:600;line-height:1.8;background:#eef0f4;color:#454c5e}
.state.current{background:#e4f5ec;color:#136c45}
.state.historical{background:#fff0dc;color:#94450a}
.state.deleted{background:#fde8e8;color:#a91b1b}
.state.tombstone{background:#fbeadb;color:#8a3f0a}
.state.unverified{background:#f7e4f7;color:#86198f}
.detail{border:1px solid var(--line);border-radius:10px;padding:14px 18px;margin:6px 0 20px;overflow-x:auto}
.detail h3{font-size:11.5pt}
.detail h4,.detail details.fold>summary{margin:18px 0 6px;font-size:8.3pt;font-weight:700;letter-spacing:.06em;text-transform:uppercase;color:var(--brand)!important}
.detail details.fold>summary{cursor:pointer}
.printnote{display:none}
.detail div[style*='background']{border-radius:8px}
.detail div[style*='background']>p:first-child{margin-top:0}
.detail div[style*='background']>p:last-child{margin-bottom:0}
.detail table[cellpadding='2'] td{overflow-wrap:anywhere}
.detail table[align]{clear:both}
.detail td[bgcolor] p{margin:0}
.detail td[bgcolor] p+p{margin-top:6px}
.detail img:not([width]){max-width:100%;height:auto}
.detail pre{background:var(--soft);border:1px solid var(--line);border-radius:8px;padding:10px 12px;font:8.8pt/1.5 var(--mono);white-space:pre-wrap;overflow-wrap:anywhere}
footer{padding:0 32px 24px;text-align:right;color:var(--dim);font-size:8.5pt}
@media (max-width:1000px){
header.top{padding:20px 16px}
.layout{display:block;padding:16px}
nav{position:static;display:flex;flex-wrap:wrap;gap:6px;max-height:none;margin-bottom:16px}
nav a{background:#fff;border:1px solid var(--line);padding:3px 12px}
main>section,main>.card{padding:14px 16px;overflow-x:auto}
footer{padding:0 16px 16px}
}
@page{size:landscape;margin:12mm}
@media print{
body{background:#fff;font-size:9.5pt}
header.top{background:none;color:var(--ink);border-bottom:2px solid var(--brand);padding:0 0 10px}
.layout{display:block;padding:12px 0 0}
nav{display:none}
main>section,main>.card{border:0;border-radius:0;box-shadow:none;padding:0;margin:0 0 16px;overflow:visible}
table.data>tbody>tr>th{position:static}
.detail{overflow:visible}
.detail details.fold::details-content{content-visibility:visible;display:block}
@supports selector(::details-content){.detail details.fold>summary{list-style:none}.detail details.fold>summary::-webkit-details-marker{display:none}}
@supports not selector(::details-content){.printnote{display:block;border:2px solid #b45309;padding:8px 12px;color:#7c2d12}}
h2,h3,h4,summary{break-after:avoid}
tr{break-inside:avoid}
footer{padding:0}
}
"""


def _static(match: re.Match[str]) -> str:
    """Turn a link of the application into plain text or a span with the link's title."""
    if match["kind"] == MESSAGE_LINK:
        return match["text"]
    plain = unescape(TAG_RE.sub("", unescape(match["title"]).replace("<br>", "\n")))
    return f"<span title='{esc(plain)}'>{match['text']}</span>"


def folded(details: str) -> str:
    """Fold the raw record and transcript blocks of a detail so they can be opened and closed."""
    if found := TRANSCRIPT_RE.match(details):
        return found["head"] + FOLD.format(TRANSCRIPT_TITLE, FOLD_TAG_RE.sub("", found["messages"]))
    return RAW_BLOCK_RE.sub(lambda match: FOLD.format(match["title"], f"<pre>{match['text']}</pre>"), details)


def inert(html: str) -> str:
    """Remove the meta tags and the links of the application from HTML."""
    return APP_LINK_RE.sub(_static, META_RE.sub("", html))


def build(title: str, subtitle: str, intro: str, sections: Sequence[tuple[str, str, str]]) -> str:
    """Build a web page from a title, an introduction and sections of a label, a heading and content."""
    links = "".join(f"<a href='#s{number}'>{esc(label)}</a>" for number, (label, _, _) in enumerate(sections, 1))
    body = "".join(f"<section id='s{number}'><h2>{heading}</h2>{inert(content)}</section>" for number, (_, heading, content) in enumerate(sections, 1))
    first = f"<div class='card'>{intro}</div>" if intro else ""
    if "<details class='fold'>" in body:
        first = PRINT_NOTE + first
    return (
        f"<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'><meta http-equiv='Content-Security-Policy' content=\"{CONTENT_POLICY}\">"
        f"<meta name='viewport' content='width=device-width, initial-scale=1'><title>{esc(title)}</title><style>{STYLE}</style></head><body>"
        f"<header class='top'><div class='app'>{esc(__appname__)}</div><h1>{esc(title)}</h1><p>{subtitle}</p></header>"
        f"<div class='layout'><nav>{links}</nav><main>{first}{body}</main></div>"
        f"<footer>{esc(__appname__)}</footer></body></html>"
    )
