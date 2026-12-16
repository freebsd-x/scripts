"""What a run leaves: junit.xml for machines, index.html for people."""

import html
import os
import time
import xml.etree.ElementTree as ET


class Result:
    def __init__(self, suite, name, doc):
        self.suite, self.name, self.doc = suite, name, doc
        self.status, self.why, self.seconds = "pass", "", 0.0
        self.shots, self.facts = [], []


def write(folder, target, facts, results):
    bad = [r for r in results if r.status == "fail"]
    skipped = [r for r in results if r.status == "skip"]
    top = ET.Element("testsuite", name="freebsd-x." + target, tests=str(len(results)), failures=str(len(bad)),
                     skipped=str(len(skipped)), time=f"{sum(r.seconds for r in results):.1f}",
                     timestamp=time.strftime("%Y-%m-%dT%H:%M:%S"))
    for r in results:
        case = ET.SubElement(top, "testcase", classname=r.suite, name=r.name, time=f"{r.seconds:.1f}")
        if r.status == "fail":
            ET.SubElement(case, "failure", message=r.why)
        if r.status == "skip":
            ET.SubElement(case, "skipped", message=r.why)
        if r.facts:
            ET.SubElement(case, "system-out").text = "\n".join(r.facts)
    ET.ElementTree(top).write(os.path.join(folder, "junit.xml"), encoding="utf-8", xml_declaration=True)

    e = html.escape
    rows = []
    for r in results:
        pics = "".join(f'<a href="{e(p)}"><img src="{e(p)}" alt="{e(p)}" loading="lazy"></a>' for p in r.shots)
        notes = "".join(f"<li>{e(f)}</li>" for f in r.facts)
        rows.append(f'<section class="{r.status}"><h2><b>{r.status.upper()}</b> {e(r.suite)} / {e(r.name)} '
                    f"<small>{r.seconds:.1f} s</small></h2><p>{e(r.doc)}</p>"
                    + (f"<pre>{e(r.why)}</pre>" if r.why else "") + (f"<ul>{notes}</ul>" if notes else "") + pics + "</section>")
    passed = len(results) - len(bad) - len(skipped)
    with open(os.path.join(folder, "index.html"), "w") as f:
        f.write(f"""<!DOCTYPE html><html lang="en"><meta charset="utf-8"><title>FreeBSD-X test run</title>
<meta name="viewport" content="width=device-width">
<style>:root{{color-scheme:light dark}}body{{font:15px/1.45 system-ui,sans-serif;max-width:70rem;margin:2rem auto;padding:0 1rem}}
section{{border-left:4px solid #2a9d4a;padding:.2rem 1rem;margin:1.2rem 0}}section.fail{{border-color:#d23}}section.skip{{border-color:#999}}
h2{{font-size:1.05rem;margin:.3rem 0}}small{{font-weight:normal;opacity:.7}}img{{width:20rem;max-width:100%;margin:.3rem .6rem .3rem 0;border:1px solid #8886}}
pre{{white-space:pre-wrap}}</style>
<h1>FreeBSD-X on {e(target)}: {passed} passed, {len(bad)} failed, {len(skipped)} skipped</h1>
<ul>{"".join(f"<li>{e(x)}</li>" for x in facts)}</ul>{"".join(rows)}</html>
""")
