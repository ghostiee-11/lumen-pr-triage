"""Self-updating triage board for open holoviz/lumen PRs.

Run: panel serve app.py --port 5007
The GitHub fetch runs server-side on a schedule (see data.py), so it keeps updating with no tab open.
"""
import html

import holoviews as hv
import hvplot.pandas  # noqa: F401  registers .hvplot
import pandas as pd
import panel as pn
import panel_material_ui as pmui
import param

from data import BUCKETS, FETCH_MIN, REPO, STORE, flow_frames, is_bot, login, refresh_store, size_label

pn.extension("tabulator", notifications=True)
hv.extension("bokeh")

# ---------------------------------------------------------------- look

INK, MUTED, LINE, PAPER, ACCENT = "#1f2a37", "#6b7685", "#d5dae1", "#eef0f3", "#2f6fd0"
CI_COLOR = {"SUCCESS": "#2f8f5b", "FAILURE": "#d0453b", "ERROR": "#d0453b", "PENDING": "#c98a1a", "EXPECTED": "#c98a1a", "NONE": "#b3bac5"}
CI_TEXT = {"SUCCESS": "passing", "FAILURE": "failing", "ERROR": "failing", "PENDING": "running", "EXPECTED": "waiting", "NONE": "no checks"}
REVIEW_TEXT = {"APPROVED": "approved", "CHANGES_REQUESTED": "changes requested", "REVIEW_REQUIRED": "needs review", "NONE": "no review"}
REVIEW_COLOR = {"APPROVED": "#2f8f5b", "CHANGES_REQUESTED": "#d0453b", "REVIEW_REQUIRED": MUTED, "NONE": "#b3bac5"}
SIZE_COLOR = {"XS": "#2f8f5b", "S": "#5aa46f", "M": "#c98a1a", "L": "#d06a2a", "XL": "#d0453b"}
FLOW_COLOR = {"opened": ACCENT, "merged": "#2f8f5b", "closed unmerged": "#b3bac5"}

FONT = "'Instrument Sans', system-ui, sans-serif"
pn.config.css_files.append("https://fonts.googleapis.com/css2?family=Instrument+Sans:wght@400;500;600;700&display=swap")
pn.config.raw_css.append(f"""
:root {{ --body-font: {FONT}; --bokeh-font-family: {FONT}; --font-family: {FONT}; }}
body {{ font-variant-numeric: tabular-nums; }}
a {{ color: {ACCENT}; text-decoration: none; }}
a:hover {{ text-decoration: underline; }}
""")

THEME = {
    "palette": {"primary": {"main": ACCENT}, "background": {"default": PAPER, "paper": "#ffffff"},
                "text": {"primary": INK, "secondary": MUTED}, "divider": LINE},
    "typography": {"fontFamily": FONT, "button": {"textTransform": "none", "fontWeight": 600}},
    "shape": {"borderRadius": 8},
    "components": {"MuiPaper": {"styleOverrides": {"root": {"backgroundImage": "none"}}}},
}

TABLE_CSS = f"""
.tabulator {{ font-family: inherit; font-size: 13px; border: none; background: #fff; }}
.tabulator .tabulator-header {{ background: #fff; border-bottom: 2px solid {LINE}; color: {MUTED}; font-weight: 600; }}
.tabulator .tabulator-header .tabulator-col {{ background: transparent; border-right: none; }}
.tabulator-row {{ border-bottom: 1px solid #edf0f3; }}
.tabulator .tabulator-row .tabulator-cell {{ border-right: none; padding: 11px 10px; white-space: normal; overflow-wrap: anywhere; }}
.tabulator .tabulator-tableholder .tabulator-table .tabulator-row.tabulator-selectable:hover {{ background: #f5f8fd; color: {INK}; cursor: pointer; }}
.tabulator .tabulator-tableholder .tabulator-table .tabulator-row.tabulator-selected {{ background: #e8effb; color: {INK}; box-shadow: inset 3px 0 0 {ACCENT}; }}
.tabulator-row-even {{ background: #fff; }}
.tabulator .tabulator-footer {{ background: #fff; border-top: 1px solid {LINE}; }}
"""


def style_plot(plot, element):
    """Bokeh hook: house font, no outline, quiet axes."""
    p = plot.state
    p.outline_line_color = None
    p.background_fill_color = None
    p.border_fill_color = None
    for ax in p.axis:
        ax.major_label_text_font = ax.axis_label_text_font = "Instrument Sans"
        ax.major_label_text_color = ax.axis_label_text_color = MUTED
        ax.axis_line_color = LINE
        ax.major_tick_line_color = None
        ax.minor_tick_line_color = None
        ax.axis_label_text_font_style = "normal"
    for g in p.grid:
        g.grid_line_color = "#e9ecf0"


CHART = dict(responsive=True, height=260, toolbar=None, fontscale=1.05)


def esc(s):
    return html.escape(str(s or ""))


def dot(text, color, title=""):
    return (f'<span title="{esc(title)}" style="display:inline-flex;align-items:center;gap:6px;white-space:nowrap">'
            f'<span style="width:8px;height:8px;border-radius:50%;background:{color};flex:none"></span>{esc(text)}</span>')


def chip(text, color):
    return (f'<span style="border:1px solid {color};color:{color};border-radius:4px;padding:0 6px;'
            f'font-size:11px;font-weight:600;white-space:nowrap">{esc(text)}</span>')


def gh_link(n, kind="pull"):
    return f'<a href="https://github.com/{REPO}/{kind}/{n}" target="_blank">#{n}</a>'


def idle_color(d):
    return "#2f8f5b" if d <= 3 else MUTED if d <= 14 else "#d06a2a" if d <= 45 else "#d0453b"


def plural(n, one, many=None):
    return f"{n} {one if n == 1 else (many or one + 's')}"


def table_frame(df):
    return pd.DataFrame({
        "number": df.number,
        "PR": df.number.map(lambda n: f'<b>{gh_link(n)}</b>'),
        "Pull request": [
            f'<div style="font-weight:500;line-height:1.35">{esc(t)}</div>'
            f'<div style="font-size:12px;color:{MUTED};margin-top:3px">{esc(a)}'
            + (" fixes " + " ".join(gh_link(i, "issues") for i in iss) if iss else "")
            + "".join(" " + chip(lb, MUTED) for lb in labels) + (" " + chip("draft", "#8b94a3") if d else "") + "</div>"
            for t, a, iss, labels, d in zip(df.title, df.author, df.issues, df.labels, df.draft)],
        "Bucket": df.bucket.map(lambda b: dot(b, BUCKETS[b][0])),
        "Checks": df.ci.map(lambda c: dot(CI_TEXT.get(c, c.lower()), CI_COLOR.get(c, "#b3bac5"))),
        "Review": df.review.map(lambda r: f'<span style="color:{REVIEW_COLOR.get(r, MUTED)}">{REVIEW_TEXT.get(r, r.lower())}</span>'),
        "Ball with": df.wait.map(lambda w: f'<span style="color:{ACCENT if w == "maintainers" else MUTED}">{w}</span>'),
        "Size": [f'<span title="{n} lines, {f} files" style="color:{SIZE_COLOR[size_label(n)]};font-weight:600">{size_label(n)}</span>'
                 for n, f in zip(df.lines, df.files)],
        "Idle": df.idle.map(lambda d: f'<span style="color:{idle_color(d)};font-weight:600">{d}d</span>'),
        "Age": df.age.map(lambda d: f'<span style="color:{MUTED}">{d}d</span>'),
    })


class QueueMap(pn.custom.JSComponent):
    """Every open PR as a tile, grouped by bucket. Click a tile to open it, a bucket name to filter by it."""

    groups = param.List()
    items = param.List()
    selected = param.Integer(default=0)
    bucket = param.String(default="All")

    _esm = """
export function render({ model, el }) {
  const draw = () => {
    el.replaceChildren()
    const wrap = document.createElement('div'); wrap.className = 'map'
    for (const g of model.groups) {
      const tiles = model.items.filter(i => i.b === g.name)
      if (!tiles.length) continue
      const grp = document.createElement('section')
      grp.className = 'grp' + (model.bucket !== 'All' && model.bucket !== g.name ? ' dim' : '') + (model.bucket === g.name ? ' on' : '')
      grp.style.setProperty('--c', g.color)
      const head = document.createElement('button'); head.className = 'head'
      head.title = model.bucket === g.name ? 'Show all buckets' : `Show only ${g.name}`
      const name = document.createElement('span'); name.textContent = g.name
      const count = document.createElement('span'); count.className = 'count'; count.textContent = tiles.length
      head.append(name, count)
      head.onclick = () => { model.bucket = model.bucket === g.name ? 'All' : g.name }
      const box = document.createElement('div'); box.className = 'tiles'
      for (const it of tiles) {
        const t = document.createElement('button')
        t.className = 'tile' + (it.idle > 30 ? ' stale' : '') + (it.n === model.selected ? ' sel' : '')
        t.textContent = it.n
        t.title = `#${it.n} ${it.title}\\n${it.author}, idle ${it.idle} days`
        t.setAttribute('aria-label', t.title)
        t.onclick = () => { model.selected = it.n }
        box.append(t)
      }
      grp.append(head, box); wrap.append(grp)
    }
    el.append(wrap)
  }
  draw()
  for (const p of ['groups', 'items', 'selected', 'bucket']) model.on(p, draw)
}
"""
    _stylesheets = [f"""
:host {{ font-family: {FONT}; }}
.map {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(250px, 1fr)); gap: 22px 28px; }}
.grp {{ transition: opacity .15s; }}
.grp.dim {{ opacity: .28; }}
.head {{ all: unset; box-sizing: border-box; width: 100%; display: flex; justify-content: space-between; align-items: baseline;
        font-size: 13px; font-weight: 600; color: {INK}; border-bottom: 2px solid var(--c); padding: 0 0 5px; margin-bottom: 9px; cursor: pointer; }}
.head:hover .count, .grp.on .count {{ background: var(--c); color: #fff; }}
.head:focus-visible {{ outline: 2px solid {INK}; outline-offset: 3px; }}
.count {{ color: var(--c); border-radius: 10px; padding: 0 8px; font-variant-numeric: tabular-nums; }}
.tiles {{ display: flex; flex-wrap: wrap; gap: 4px; }}
.tile {{ width: 48px; height: 28px; border: none; border-radius: 4px; background: var(--c); color: #fff;
        font: 600 11px/28px {FONT}; font-variant-numeric: tabular-nums; cursor: pointer; padding: 0; }}
.tile.stale {{ background: repeating-linear-gradient(135deg, var(--c) 0 5px, color-mix(in srgb, var(--c) 70%, #fff) 5px 9px); }}
.tile:hover {{ filter: brightness(1.12); }}
.tile:focus-visible, .tile.sel {{ outline: 3px solid {INK}; outline-offset: 2px; }}
@media (prefers-reduced-motion: reduce) {{ .grp {{ transition: none; }} }}
"""]


def legend_html():
    return (f'<div style="display:flex;gap:18px;flex-wrap:wrap;font-size:12px;color:{MUTED};margin-top:6px">'
            f'<span>Click a bucket name to filter, a tile to open the PR.</span>'
            f'<span style="display:inline-flex;align-items:center;gap:6px"><span style="width:22px;height:12px;border-radius:2px;'
            f'background:repeating-linear-gradient(135deg,#8b94a3 0 4px,#c9ced6 4px 7px)"></span>quiet for over a month</span></div>')


def summary_html(df):
    live = df[~df.draft]
    n = lambda b: int((df.bucket == b).sum())
    w = int((live.wait == 'maintainers').sum())
    parts = [f"{w} {'is' if w == 1 else 'are'} waiting on maintainers"]
    parts.append(f"{n('Merge now')} ready to merge")
    parts.append(f"{n('CI red')} with failing CI")
    parts.append(f"{n('Duplicate')} duplicating another PR")
    tail = f"{plural(int((live.idle > 30).sum()), 'non-draft PR has', 'non-draft PRs have')} been quiet for over a month."
    return (f'<p style="font-size:22px;line-height:1.35;font-weight:500;margin:4px 0 2px;max-width:62ch;color:{INK}">'
            f'{esc(len(df))} open pull requests. {esc(parts[0])}; {esc(", ".join(parts[1:]))}.</p>'
            f'<p style="font-size:15px;color:{MUTED};margin:0">{esc(tail)}</p>')


def detail_html(n):
    pr = STORE["raw"].get(n)
    if pr is None:
        return empty_detail()
    row = STORE["df"].set_index("number").loc[n]
    color, why, todo = BUCKETS[row.bucket]
    reviews = {login(r): r["state"] for r in pr["reviews"]["nodes"] if not is_bot(login(r))}
    requested = [x["requestedReviewer"].get("login") or x["requestedReviewer"].get("name")
                 for x in pr["reviewRequests"]["nodes"] if x["requestedReviewer"]]
    comments = [c for c in pr["comments"]["nodes"] if not is_bot(login(c))]
    body = (pr["body"] or "").strip() or "No description."
    body = body if len(body) < 3000 else body[:3000] + "\n[truncated, open on GitHub]"
    files = pr["files"]["nodes"]
    cmds = [f"gh pr checkout {n}", f"gh pr diff {n} -R {REPO}"]
    if row.bucket == "Merge now":
        cmds.append(f"gh pr merge {n} -R {REPO} --squash")
    if row.failed:
        cmds.append(f"gh pr checks {n} -R {REPO}")
    issues = "".join(f'<li>{gh_link(i["number"], "issues")} {esc(i["title"])} <span style="color:{MUTED}">({i["state"].lower()})</span></li>'
                     for i in pr["closingIssuesReferences"]["nodes"]) or f'<li style="color:{MUTED}">None linked</li>'
    rv = "".join(f'<li>{esc(k)}: <span style="color:{REVIEW_COLOR.get(v, MUTED)}">{REVIEW_TEXT.get(v, v.replace("_", " ").lower())}</span></li>'
                 for k, v in reviews.items()) or f'<li style="color:{MUTED}">No reviews yet</li>'
    if requested:
        rv += f'<li style="color:{MUTED}">Requested: {esc(", ".join(requested))}</li>'
    sec = lambda title, inner: f'<h4 style="margin:18px 0 6px;font-size:13px;color:{MUTED};font-weight:600">{title}</h4>{inner}'
    det = lambda title, inner: (f'<details style="margin-top:10px;border-top:1px solid {LINE};padding-top:8px">'
                                f'<summary style="cursor:pointer;font-weight:600;font-size:13px">{title}</summary>{inner}</details>')
    return f"""
<div style="font-size:14px;line-height:1.5;color:{INK}">
<div style="display:flex;align-items:baseline;gap:10px">
  <a href="{esc(pr['url'])}" target="_blank" style="font-size:34px;font-weight:700;color:{color};letter-spacing:-.02em">#{n}</a>
  <span style="color:{color};font-weight:600">{esc(row.bucket)}</span>
</div>
<div style="font-size:18px;font-weight:600;margin:2px 0 6px;max-width:60ch">{esc(pr['title'])}</div>
<div style="color:{MUTED};font-size:13px">{esc(row.author)} opened this {plural(int(row.age), 'day')} ago, last activity {plural(int(row.idle), 'day')} ago.
+{pr['additions']} −{pr['deletions']} across {plural(int(row.files), 'file')}, {plural(int(row.comments), 'comment')}.</div>
<div style="display:flex;gap:16px;flex-wrap:wrap;margin:10px 0">
  {dot('CI ' + CI_TEXT.get(row.ci, row.ci.lower()), CI_COLOR.get(row.ci, '#b3bac5'))}
  {dot(REVIEW_TEXT.get(row.review, row.review.lower()), REVIEW_COLOR.get(row.review, MUTED))}
  {dot('conflicts with main' if row.merge == 'CONFLICTING' else 'merges cleanly', '#d06a2a' if row.merge == 'CONFLICTING' else '#2f8f5b')}
  {dot('ball with ' + row.wait, ACCENT if row.wait == 'maintainers' else MUTED)}
</div>
<div style="background:color-mix(in srgb, {color} 9%, #fff);border-left:3px solid {color};padding:10px 12px;border-radius:0 4px 4px 0">
  <div>{esc(why)}</div><div style="font-weight:600;margin-top:2px">{esc(todo)}</div>
</div>
{sec('Fixes', f'<ul style="margin:0;padding-left:18px">{issues}</ul>')}
{sec('Duplicates', ' '.join(gh_link(d) for d in row.dupes)) if row.dupes else ''}
{sec('Reviews', f'<ul style="margin:0;padding-left:18px">{rv}</ul>')}
{sec('Failing checks', '<ul style="margin:0;padding-left:18px">' + ''.join(f'<li>{esc(f)}</li>' for f in row.failed) + '</ul>') if row.failed else ''}
{sec('Commands', f'<pre style="background:{INK};color:#e8ecf1;padding:10px 12px;border-radius:4px;font-size:12px;overflow:auto;margin:0">' + esc(chr(10).join(cmds)) + '</pre>')}
{det('Description', f'<div style="white-space:pre-wrap;font-size:13px;max-height:360px;overflow:auto;margin-top:6px">{esc(body)}</div>')}
{det(f'Files ({row.files})', '<ul style="font-size:12px;padding-left:18px">' + ''.join(f'<li>{esc(f["path"])} <span style="color:#2f8f5b">+{f["additions"]}</span> <span style="color:#d0453b">−{f["deletions"]}</span></li>' for f in files) + ('<li>…</li>' if row.files > len(files) else '') + '</ul>')}
{det('Latest comments', ''.join(f'<p style="font-size:13px;margin:8px 0"><b>{esc(login(c))}</b> <span style="color:{MUTED}">{c["createdAt"][:10]}</span><br>{esc(c["bodyText"][:400])}</p>' for c in reversed(comments)) or f'<p style="color:{MUTED}">No comments.</p>')}
</div>"""


def empty_detail():
    return (f'<div style="color:{MUTED};font-size:14px;padding:24px 4px;line-height:1.6">'
            f'Click a tile in the map or a row in the table to see that PR: why it is in its bucket, what to do next, '
            f'linked issues, reviews, failing checks, files and the latest comments.</div>')


# ---------------------------------------------------------------- charts

def queue_chart(daily):
    area = daily.hvplot.area(x="day", y="open", color=ACCENT, alpha=0.18, line_alpha=0, xlabel="", ylabel="Open PRs", **CHART)
    line = daily.hvplot.line(x="day", y="open", color=ACCENT, line_width=2.5, **CHART).opts(tools=["hover"])
    return (area * line).opts(hooks=[style_plot])


def flow_chart(weekly):
    w = weekly.melt(id_vars="week", var_name="kind", value_name="PRs")
    colors = [FLOW_COLOR[k] for k in w.kind.unique()]
    lines = w.hvplot.line(x="week", y="PRs", by="kind", color=colors,
                          line_width=2.5, xlabel="", ylabel="PRs per week", **CHART)
    dots = w.hvplot.scatter(x="week", y="PRs", by="kind", color=colors, size=40, **CHART)
    return (lines * dots).opts(legend_position="top_left", tools=["hover"], hooks=[style_plot], legend_opts={"label_text_font": "Instrument Sans"})


def scatter_chart(df, on_pick):
    d = df.assign(idle1=df.idle + 1, lines1=df.lines.clip(lower=1), color=df.bucket.map(lambda b: BUCKETS[b][0]))
    pts = hv.Points(d, kdims=["idle1", "lines1"], vdims=["number", "title", "bucket", "author", "color"]).opts(
        color="color", size=11, alpha=0.85, line_color="white", logx=True, logy=True, tools=["hover", "tap"],
        xlim=(0.8, d.idle1.max() * 1.5), ylim=(0.8, d.lines1.max() * 2),
        nonselection_alpha=0.85, selection_line_color=INK, selection_line_width=2,
        xlabel="Days since last activity, plus one (log)", ylabel="Lines changed (log)", responsive=True, height=320,
        hooks=[style_plot], toolbar=None, fontscale=1.05,
        hover_tooltips=[("PR", "#@number"), ("", "@title"), ("Bucket", "@bucket"), ("Author", "@author")],
    )
    sel = hv.streams.Selection1D(source=pts)
    sel.add_subscriber(lambda index: index and on_pick(int(d.iloc[index[0]].number)))
    return pts


def hbar(series, colors=None, color=ACCENT, height=260):
    c = series[::-1].rename_axis("name").reset_index(name="PRs")
    c["color"] = [(colors or {}).get(k, color) for k in c.name]
    return hv.Bars(c, "name", ["PRs", "color"]).opts(
        color="color", invert_axes=True, responsive=True, height=height, hooks=[style_plot], toolbar=None,
        tools=["hover"], xlabel="", ylabel="", line_color=None, bar_width=0.7, fontscale=1.05,
    )


def card(title, obj, sub=""):
    head = pn.pane.HTML(f'<div style="font-size:15px;font-weight:600;color:{INK}">{esc(title)}</div>'
                        + (f'<div style="font-size:12px;color:{MUTED};margin-top:2px">{esc(sub)}</div>' if sub else ""),
                        sizing_mode="stretch_width", margin=(0, 0, 6, 0))
    return pmui.Paper(head, obj, elevation=0, sizing_mode="stretch_width",
                      sx={"p": 2.5, "border": f"1px solid {LINE}", "flex": "1 1 480px"}, margin=0)


# ---------------------------------------------------------------- session UI

def ui():
    search = pmui.TextInput(label="Search", placeholder="Title, #number or author", sizing_mode="stretch_width")
    authors = pmui.MultiChoice(label="Authors", options=[], sizing_mode="stretch_width")
    labels = pmui.MultiChoice(label="Labels", options=[], sizing_mode="stretch_width")
    ci = pmui.CheckButtonGroup(label="Checks", options={"Pass": "SUCCESS", "Fail": "FAILURE", "Running": "PENDING", "None": "NONE"},
                               size="small", sizing_mode="stretch_width")
    wait = pmui.RadioButtonGroup(label="Ball with", options={"Anyone": "any", "Maintainers": "maintainers", "Author": "author"},
                                 value="any", size="small", sizing_mode="stretch_width")
    sizes = pmui.CheckButtonGroup(label="Size", options=list(SIZE_COLOR), size="small", sizing_mode="stretch_width")
    idle = pmui.IntRangeSlider(label="Days since last activity", start=0, end=400, value=(0, 400), sizing_mode="stretch_width")
    drafts = pmui.Switch(label="Hide drafts", value=False)
    reset = pmui.Button(label="Clear filters", icon="filter_alt_off", variant="text", sizing_mode="stretch_width")
    refresh_btn = pmui.Button(label="Refresh now", icon="refresh", variant="outlined", color="light")
    status = pn.pane.HTML(styles={"color": "#fff", "font-size": "13px", "opacity": ".85"}, align="center")

    summary = pn.pane.HTML(sizing_mode="stretch_width", margin=(0, 0, 8, 0))
    trends = [pn.indicators.Trend(name=n, data={"x": [0, 1], "y": [0, 0]}, plot_type=t, plot_color=c, height=118,
                                  sizing_mode="stretch_width", margin=(0, 8))
              for n, t, c in [("Open PRs, last 90 days", "area", ACCENT), ("Opened per week", "bar", "#6b8fd6"),
                              ("Merged per week", "bar", "#2f8f5b"), ("Closed unmerged per week", "bar", "#8b94a3")]]
    qmap = QueueMap(sizing_mode="stretch_width", margin=(4, 0, 0, 0))
    table_head = pn.pane.HTML(sizing_mode="stretch_width")
    table = pn.widgets.Tabulator(
        pd.DataFrame(), formatters={c: {"type": "html"} for c in ["PR", "Pull request", "Bucket", "Checks", "Review", "Ball with", "Size", "Idle", "Age"]},
        hidden_columns=["number"], show_index=False, disabled=True, selectable=1, pagination="local", page_size=15,
        sizing_mode="stretch_width", layout="fit_columns", theme="simple", stylesheets=[TABLE_CSS],
        widths={"PR": 70, "Bucket": 140, "Checks": 110, "Review": 130, "Ball with": 104, "Size": 60, "Idle": 62, "Age": 62},
    )
    detail = pn.pane.HTML(empty_detail(), sizing_mode="stretch_width")
    open_gh = pmui.Button(label="Open on GitHub", icon="open_in_new", variant="contained", target="_blank", visible=False)
    close_ctx = pmui.Button(label="Close", icon="close", variant="text")
    feed = pn.pane.HTML(sizing_mode="stretch_width")
    queue_pane, flow_pane, scatter_pane = (pn.pane.HoloViews(sizing_mode="stretch_width") for _ in range(3))
    bucket_pane, author_pane = pn.pane.HoloViews(sizing_mode="stretch_width"), pn.pane.HoloViews(sizing_mode="stretch_width")
    seen = {"version": -1}
    page = None

    def filtered():
        df = STORE["df"]
        if df is None:
            return df
        q = (search.value_input or "").strip().lower().lstrip("#")
        if q:
            df = df[df.title.str.lower().str.contains(q, regex=False) | df.author.str.lower().str.contains(q, regex=False)
                    | df.number.astype(str).str.startswith(q)]
        if authors.value:
            df = df[df.author.isin(authors.value)]
        if labels.value:
            df = df[df.labels.map(lambda ls: bool(set(ls) & set(labels.value)))]
        if ci.value:
            df = df[df.ci.replace({"ERROR": "FAILURE", "EXPECTED": "PENDING"}).isin(ci.value)]
        if wait.value != "any":
            df = df[df.wait == wait.value]
        if sizes.value:
            df = df[df.lines.map(size_label).isin(sizes.value)]
        if drafts.value:
            df = df[~df.draft]
        return df[df.idle.between(*idle.value)]

    def render_table(*_):
        df = filtered()
        if df is None:
            return
        qmap.param.update(
            groups=[{"name": b, "color": c[0]} for b, c in BUCKETS.items()],
            items=[{"n": int(r.number), "b": r.bucket, "title": r.title, "author": r.author, "idle": int(r.idle)}
                   for r in df.sort_values("number").itertuples()],
        )
        b = qmap.bucket
        if b != "All":
            df = df[df.bucket == b]
            color, why, todo = BUCKETS[b]
            head = (f'<div style="display:flex;gap:14px;align-items:baseline;flex-wrap:wrap">'
                    f'<span style="font-size:18px;font-weight:600;color:{color}">{esc(b)}</span>'
                    f'<span style="color:{MUTED}">{plural(len(df), "PR")}. {esc(why)}</span>'
                    f'<span style="font-weight:600">{esc(todo)}</span></div>')
        else:
            head = (f'<div style="display:flex;gap:14px;align-items:baseline"><span style="font-size:18px;font-weight:600">All buckets</span>'
                    f'<span style="color:{MUTED}">{plural(len(df), "PR")}, most urgent bucket first, stalest first within each.</span></div>')
        table_head.object = head
        if b == "Review queue":
            df = df.sort_values("lines")
        else:
            df = df.assign(_o=df.bucket.map({k: i for i, k in enumerate(BUCKETS)})).sort_values(["_o", "idle"], ascending=[True, False])
        table.value = table_frame(df)
        if df.empty:
            table_head.object += f'<p style="color:{MUTED}">No PRs match these filters. Clear filters to see all of them.</p>'

    def render_all():
        df = STORE["df"]
        err = f' <b style="color:#ffb4ad">Last fetch failed: {esc(STORE["error"])}</b>' if STORE["error"] else ""
        status.object = f'Updated {esc(STORE["stamp"])}, checks GitHub every {FETCH_MIN} minutes.{err}'
        if df is None:
            summary.object = f'<p style="font-size:18px;color:{MUTED}">Fetching open PRs from GitHub…</p>'
            return
        summary.object = summary_html(df)
        authors.options = sorted(df.author.unique(), key=str.lower)
        labels.options = sorted({lb for ls in df.labels for lb in ls})
        full = idle.value == (idle.start, idle.end)
        idle.end = max(int(df.idle.max()), 1)
        if full or idle.value[1] > idle.end:
            idle.value = (0, idle.end)

        daily, weekly = flow_frames(STORE["flow"])
        done = weekly[weekly.week <= pd.Timestamp.now().normalize() - pd.Timedelta(days=7)]  # full weeks only
        trends[0].data = {"x": list(range(len(daily))), "y": daily.open.tolist()}
        for t, col in zip(trends[1:], ["opened", "merged", "closed unmerged"]):
            t.data = {"x": list(range(len(done))), "y": done[col].tolist()}
        queue_pane.object = queue_chart(daily)
        flow_pane.object = flow_chart(weekly)
        scatter_pane.object = scatter_chart(df[~df.draft], pick)
        bucket_pane.object = hbar(df.bucket.value_counts().reindex(list(BUCKETS)).fillna(0).astype(int),
                                  colors={b: c[0] for b, c in BUCKETS.items()})
        author_pane.object = hbar(df.author.value_counts().head(10))
        feed.object = "".join(
            f'<div style="font-size:13px;line-height:1.45;padding:9px 0;border-bottom:1px solid {LINE}">'
            f'<div style="color:{MUTED};font-size:12px">{esc(e["at"])}</div>{esc(e["event"])}</div>'
            for e in reversed(STORE["events"][-60:])
        ) or f'<p style="color:{MUTED};font-size:13px">Nothing has changed since the board started. New, moved, merged and closed PRs show up here.</p>'
        render_table()
        if qmap.selected in STORE["raw"]:
            detail.object = detail_html(qmap.selected)

    def poll():
        if STORE["version"] != seen["version"]:
            first = seen["version"] == -1
            seen["version"] = STORE["version"]
            render_all()
            if not first and STORE.get("fresh") and pn.state.notifications:
                pn.state.notifications.info(f"{plural(STORE['fresh'], 'PR')} changed. See What changed.", duration=8000)

    def pick(n):
        qmap.selected = n

    def show(event):
        n = event.new
        if n in STORE["raw"]:
            detail.object = detail_html(n)
            open_gh.param.update(href=STORE["raw"][n]["url"], visible=True)
            page.contextbar_open = True

    def on_select(event):
        if event.new:
            pick(int(table.value.iloc[event.new[0]]["number"]))

    async def on_refresh(_):
        refresh_btn.loading = True
        await refresh_store()
        refresh_btn.loading = False
        poll()

    def on_reset(_):
        search.value = ""
        authors.value, labels.value, ci.value, sizes.value = [], [], [], []
        wait.value, drafts.value, qmap.bucket = "any", False, "All"
        idle.value = (0, idle.end)

    for w in (search, authors, labels, ci, wait, sizes, idle, drafts):
        w.param.watch(render_table, "value")
    search.param.watch(render_table, "value_input")
    qmap.param.watch(render_table, "bucket")
    qmap.param.watch(show, "selected")
    table.param.watch(on_select, "selection")
    refresh_btn.on_click(on_refresh)
    reset.on_click(on_reset)
    close_ctx.on_click(lambda _: setattr(page, "contextbar_open", False))

    panel = lambda *objs, **kw: pmui.Paper(*objs, elevation=0, sizing_mode="stretch_width",
                                           sx={"p": 3, "border": f"1px solid {LINE}"}, margin=(0, 0, 16, 0), **kw)
    board = pn.Column(
        panel(summary, pn.Row(*trends, sizing_mode="stretch_width", margin=(8, -8, 0, -8))),
        panel(qmap, pn.pane.HTML(legend_html(), sizing_mode="stretch_width")),
        panel(table_head, table),
        sizing_mode="stretch_width",
    )
    insights = pn.Column(
        pn.FlexBox(
            card("Open queue", queue_pane, "Open PRs each day over the last 90 days"),
            card("Flow", flow_pane, "PRs opened, merged and closed without merging, per week"),
            gap="16px", sizing_mode="stretch_width",
        ),
        pn.Spacer(height=16),
        card("Where the old and big PRs are", scatter_pane, "Each dot is a non-draft PR. Click one to open it."),
        pn.Spacer(height=16),
        pn.FlexBox(card("By bucket", bucket_pane), card("Who opened them", author_pane, "Top 10 authors of open PRs"),
                   gap="16px", sizing_mode="stretch_width"),
        sizing_mode="stretch_width",
    )
    label = lambda t: pn.pane.HTML(f'<div style="font-size:15px;font-weight:600;color:{INK};margin:18px 0 0">{t}</div>')
    page = pmui.Page(
        title="Lumen PR triage",
        header=[pn.Row(status, refresh_btn, align="center", margin=(0, 12))],
        sidebar=[search, authors, labels, ci, wait, sizes, idle, drafts, reset, pmui.Divider(), label("What changed"), feed],
        main=[pmui.Tabs(("Board", board), ("Insights", insights), dynamic=True, sizing_mode="stretch_width")],
        contextbar=[pn.Row(open_gh, close_ctx, sizing_mode="stretch_width"), detail],
        contextbar_open=False, contextbar_width=480, sidebar_width=300,
        theme_config=THEME, theme_toggle=False,
    )
    poll()
    pn.state.add_periodic_callback(poll, period=10_000)
    return page


if pn.state.served:
    pn.state.schedule_task("lumen_triage_fetch", refresh_store, period=f"{FETCH_MIN}m")
    if STORE["df"] is None:
        pn.state.execute(refresh_store)
    ui().servable()
