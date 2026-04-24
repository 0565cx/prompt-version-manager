#!/usr/bin/env python3
"""
Prompt snapshot + version history with HTML/ANSI diffs.
No third-party dependencies (stdlib only).
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import html
import json
import re
import time
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
from typing import Any
import webbrowser


VERSION_RE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$", re.IGNORECASE)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    return json.loads(_read_text(path))


def _save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def store_dir(root: Path) -> Path:
    return root / ".prompt_versions"


def default_meta() -> dict[str, Any]:
    return {
        "major": 1,
        "minor": 0,
        "revision_count": 0,
        "last_version": None,
        "last_hash": None,
        "updated_at": None,
    }


def parse_optional_version(v: str | None) -> tuple[int, int, int] | None:
    if not v:
        return None
    m = VERSION_RE.match(v.strip())
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def next_auto_version(meta: dict[str, Any]) -> str:
    major = int(meta.get("major", 1))
    minor = int(meta.get("minor", 0))
    rev = int(meta.get("revision_count", 0)) + 1
    return f"v{major}.{minor}.{rev}"


def ensure_store(root: Path) -> Path:
    s = store_dir(root)
    s.mkdir(parents=True, exist_ok=True)
    (s / "snapshots").mkdir(parents=True, exist_ok=True)
    (s / "diffs").mkdir(parents=True, exist_ok=True)
    meta_path = s / "meta.json"
    if not meta_path.exists():
        meta = default_meta()
        _save_json(meta_path, meta)
    idx_path = s / "index.json"
    if not idx_path.exists():
        _save_json(idx_path, [])
    return s


def load_meta_index(root: Path) -> tuple[Path, dict[str, Any], list[dict[str, Any]]]:
    s = ensure_store(root)
    meta = _load_json(s / "meta.json", default_meta())
    for k, v in default_meta().items():
        meta.setdefault(k, v)
    index = _load_json(s / "index.json", [])
    if not isinstance(index, list):
        raise SystemExit("index.json is corrupted (expected a list).")
    return s, meta, index


def snapshot_path(store: Path, version: str) -> Path:
    safe = version.replace("/", "_").replace("\\", "_")
    return store / "snapshots" / f"{safe}.txt"


def line_change_stats(prev_lines: list[str], new_lines: list[str]) -> int:
    # Cheap proxy: sum of removed + added lines in opcodes (not minimal edit distance).
    sm = difflib.SequenceMatcher(a=prev_lines, b=new_lines, autojunk=False)
    added = removed = 0
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "delete":
            removed += i2 - i1
        elif tag == "insert":
            added += j2 - j1
        elif tag == "replace":
            removed += i2 - i1
            added += j2 - j1
    return added + removed


def cmd_init(root: Path) -> None:
    ensure_store(root)
    print(f"OK: initialized {store_dir(root)}")


def cmd_save(
    root: Path,
    file_path: Path,
    mode: str,
    note: str | None,
    version_override: str | None,
    adopt_baseline_from_version: bool,
    quiet: bool = False,
) -> None:
    store, meta, index = load_meta_index(root)
    if not file_path.exists():
        raise SystemExit(f"Source file not found: {file_path}")

    text = _read_text(file_path)
    h = _sha256_text(text)
    if meta.get("last_hash") == h and index:
        if not quiet:
            print("No changes since last saved version; skipped.")
        return

    prev_lines: list[str] = []
    if index:
        last = index[-1]
        sp = Path(last["snapshot_file"])
        if sp.exists():
            prev_lines = _read_text(sp).splitlines(keepends=True)

    new_lines = text.splitlines(keepends=True)
    change_lines = line_change_stats(prev_lines, new_lines) if index else len(new_lines)

    used_versions = {entry["version"] for entry in index}
    if version_override:
        ver = version_override.strip()
        if ver in used_versions:
            raise SystemExit(f"Version already exists: {ver}")
    else:
        ver = next_auto_version(meta)
        if ver in used_versions:
            raise SystemExit(
                f"Auto version {ver} already exists; repair index.json or delete the snapshot."
            )

    meta["revision_count"] = int(meta.get("revision_count", 0)) + 1

    parsed = parse_optional_version(ver)
    if adopt_baseline_from_version and parsed:
        meta["major"], meta["minor"], _ = parsed

    snap = snapshot_path(store, ver)
    _write_text(snap, text)

    entry = {
        "version": ver,
        "mode": mode,
        "source_file": str(file_path.resolve()),
        "snapshot_file": str(snap.resolve()),
        "note": note or "",
        "timestamp": _utc_now_iso(),
        "change_lines": change_lines,
        "hash": h,
    }
    index.append(entry)

    meta["last_version"] = ver
    meta["last_hash"] = h
    meta["updated_at"] = entry["timestamp"]

    _save_json(store / "meta.json", meta)
    _save_json(store / "index.json", index)

    if not quiet:
        print(f"Saved {ver} ({mode}) → {snap}")
        if note:
            print(f"Note: {note}")


def cmd_autosave(root: Path, file_path: Path, interval: float) -> None:
    if interval <= 0:
        raise SystemExit("--interval must be > 0")
    ensure_store(root)
    last: str | None = None
    print(f"Autosave watching {file_path} (every {interval}s). Ctrl+C to stop.")
    try:
        while True:
            if file_path.exists():
                t = _read_text(file_path)
                h = _sha256_text(t)
                if h != last:
                    cmd_save(root, file_path, mode="auto", note=None, version_override=None, adopt_baseline_from_version=False)
                    last = h
            time.sleep(interval)
    except KeyboardInterrupt:
        print("\nStopped autosave.")


def cmd_list(root: Path) -> None:
    _, _, index = load_meta_index(root)
    if not index:
        print("No versions yet.")
        return
    for e in index:
        print(
            f"{e['version']}\t{e['timestamp']}\t{e['mode']}\tΔlines~{e.get('change_lines', '')}\t{e.get('note', '')}"
        )


def _load_snapshot_by_version(store: Path, index: list[dict[str, Any]], version: str) -> str:
    for e in index:
        if e["version"] == version:
            p = Path(e["snapshot_file"])
            if not p.exists():
                raise SystemExit(f"Snapshot missing on disk for {version}: {p}")
            return _read_text(p)
    raise SystemExit(f"Unknown version: {version}")


def side_by_side_rows(a_lines: list[str], b_lines: list[str]) -> list[tuple[str, str, str]]:
    sm = difflib.SequenceMatcher(a=a_lines, b=b_lines, autojunk=False)
    rows: list[tuple[str, str, str]] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                rows.append(("eq", a_lines[i1 + k], b_lines[j1 + k]))
        elif tag == "delete":
            for line in a_lines[i1:i2]:
                rows.append(("del", line, ""))
        elif tag == "insert":
            for line in b_lines[j1:j2]:
                rows.append(("ins", "", line))
        else:
            la = a_lines[i1:i2]
            lb = b_lines[j1:j2]
            n = max(len(la), len(lb))
            for i in range(n):
                left = la[i] if i < len(la) else ""
                right = lb[i] if i < len(lb) else ""
                rows.append(("rep", left, right))
    return rows


def _ansi_row(kind: str, left: str, right: str) -> str:
    red = "\x1b[31m"
    green = "\x1b[32m"
    dim = "\x1b[90m"
    rst = "\x1b[0m"

    def esc(s: str, c: str) -> str:
        s1 = s.rstrip("\n")
        return f"{c}{s1}{rst}"

    if kind == "eq":
        return f"{dim}{left.rstrip(chr(10))}{rst} | {dim}{right.rstrip(chr(10))}{rst}"
    if kind == "del":
        return f"{esc(left, red)} | {dim}∅{rst}"
    if kind == "ins":
        return f"{dim}∅{rst} | {esc(right, green)}"
    return f"{esc(left, red)} | {esc(right, green)}"


def build_html_diff(
    left_label: str,
    right_label: str,
    a_lines: list[str],
    b_lines: list[str],
) -> str:
    rows = side_by_side_rows(a_lines, b_lines)
    hatch = (
        "background: repeating-linear-gradient(-45deg, #f1f1f1, #f1f1f1 6px, #e6e6e6 6px, #e6e6e6 12px);"
    )
    parts: list[str] = []
    parts.append("<!doctype html><html><head><meta charset='utf-8'>")
    parts.append("<title>Prompt diff</title>")
    parts.append(
        "<style>"
        "body{font-family:ui-monospace,SFMono-Regular,Menlo,Monaco,Consolas,monospace;margin:16px;}"
        "table{border-collapse:collapse;width:100%;table-layout:fixed;}"
        "td{vertical-align:top;border:1px solid #ddd;padding:6px 8px;white-space:pre-wrap;word-break:break-word;font-size:13px;line-height:1.45;}"
        ".hdr{font-weight:700;background:#fafafa;}"
        ".mark{background:#fff0f0;color:#b00020;}"
        ".hatch{" + hatch + "}"
        ".tag{float:right;color:#b00020;font-weight:700;}"
        "</style></head><body>"
    )
    parts.append("<table>")
    parts.append(
        f"<tr><td class='hdr'>{html.escape(left_label)}</td>"
        f"<td class='hdr'>{html.escape(right_label)}</td></tr>"
    )
    for kind, left, right in rows:
        lc = rc = ""
        lcls = rcls = ""
        if kind == "eq":
            lc = html.escape(left)
            rc = html.escape(right)
        elif kind == "del":
            lcls = "mark"
            rcls = "hatch"
            lc = html.escape(left)
            rc = ""
        elif kind == "ins":
            lcls = "hatch"
            rcls = "mark"
            lc = ""
            rc = html.escape(right)
        else:
            lcls = rcls = "mark"
            lc = html.escape(left)
            rc = html.escape(right)
        parts.append(f"<tr><td class='{lcls}'>{lc}</td><td class='{rcls}'>{rc}</td></tr>")
    parts.append("</table></body></html>")
    return "".join(parts)


def build_interactive_ui_html() -> str:
    return """<!doctype html>
<html>
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Prompt Version Manager UI</title>
  <style>
    :root { --bg:#f5f8fc; --line:#d3deea; --soft:#eaf1f8; --danger:#e6eef8; --text:#1f2f43; --muted:#5f7086; --accent:#5d7ea6; --accent-soft:#6f8fb6; }
    * { box-sizing: border-box; }
    body { margin:0; font-family: ui-sans-serif, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Arial, sans-serif; color:var(--text); background:var(--bg); }
    .top { padding:12px 16px; border-bottom:1px solid var(--line); display:flex; gap:10px; align-items:center; flex-wrap:wrap; background:#f0f5fb; position:sticky; top:0; z-index:10; }
    .top input, .top textarea, .top select, .top button { font:inherit; }
    .top button { padding:7px 12px; border:1px solid #b9c9dc; border-radius:8px; background:#ffffff; color:#2a415e; cursor:pointer; }
    .top button.primary { background:var(--accent); border-color:var(--accent); color:#fff; }
    .top .pill { background:var(--soft); border:1px solid var(--line); border-radius:999px; padding:4px 10px; color:var(--muted); }
    .layout { display:grid; grid-template-columns: 1fr 1fr; gap:0; min-height:62vh; border-bottom:1px solid var(--line); }
    .layout.third-enabled { grid-template-columns: 1fr 1fr 1fr; }
    .panel { border-right:1px solid var(--line); display:flex; flex-direction:column; }
    .panel:last-child { border-right:0; }
    .panel.third { display:none; }
    .layout.third-enabled .panel.third { display:flex; }
    .panel h3 { margin:0; padding:10px 12px; border-bottom:1px solid var(--line); font-size:14px; background:var(--soft); display:flex; align-items:center; justify-content:space-between; gap:8px; }
    .ver-inline { width:130px; padding:5px 8px; border:1px solid #bdcde0; border-radius:8px; background:#fff; color:var(--text); }
    .editor-wrap { position:relative; border-top:0; }
    textarea.editor { width:100%; height:58vh; border:0; outline:0; resize:vertical; overflow:auto; padding:12px; font: 13px/1.45 ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace; }
    textarea.editor.with-save { padding-bottom:54px; }
    .btn-inline-save { position:absolute; right:12px; bottom:12px; padding:5px 12px; border:1px solid var(--accent); border-radius:8px; background:var(--accent); color:#fff; cursor:pointer; font-size:13px; font-weight:600; line-height:1.2; }
    .btn-inline-save:hover { background:var(--accent-soft); border-color:var(--accent-soft); }
    .diff-wrap { padding:12px; }
    table.diff { width:100%; border-collapse:collapse; table-layout:fixed; font: 13px/1.45 ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace; }
    table.diff td { border:1px solid var(--line); padding:6px 8px; vertical-align:top; white-space:pre-wrap; word-break:break-word; }
    table.diff .hdr { font-weight:700; background:#edf3fa; color:#2a415e; }
    table.diff .mark { background:var(--danger); color:#2f5174; }
    table.diff .hatch { background: repeating-linear-gradient(-45deg, #eff4fa, #eff4fa 6px, #e3ebf5 6px, #e3ebf5 12px); }
    table.diff td.editable { cursor:text; }
    .char-diff { background:#f7c8cf; color:#8a1f2d; border-radius:3px; padding:0 1px; }
    .versions { padding:12px 16px 18px; }
    .versions h4 { margin:0 0 8px; font-size:14px; }
    .versions ul { margin:0; padding-left:18px; color:var(--muted); }
    .small { color:var(--muted); font-size:12px; }
    .hint-inline { color:var(--muted); font-size:11px; line-height:1.35; max-width:520px; }
    @media (max-width: 900px) { .layout, .layout.third-enabled { grid-template-columns: 1fr; } .panel { border-right:0; border-bottom:1px solid var(--line); } }
  </style>
</head>
<body>
  <div class="top">
    <button id="btnToggleThird">+ 第三个版本</button>
    <label>主版本基线:
      <input id="majorInput" type="number" value="1" min="0" style="width:70px;padding:7px 9px;border:1px solid #d1d5db;border-radius:8px;" />
    </label>
    <label>次版本基线:
      <input id="minorInput" type="number" value="0" min="0" style="width:70px;padding:7px 9px;border:1px solid #d1d5db;border-radius:8px;" />
    </label>
    <button id="btnApplyBaseline">应用主/次版本基线</button>
    <span class="hint-inline">说明：主版本基线=自动版本号第一段（vX.Y.Z 的 X，通常用于大改）；次版本基线=第二段（Y，通常用于阶段性优化）；第三段 Z 由每次有效保存自动递增。</span>
    <label><input id="adoptBaseline" type="checkbox" /> 自定义版本时同步主/次基线</label>
    <span class="pill" id="autoVerHint">自动版本: v1.0.1</span>
    <span class="small" id="autosaveHint">草稿自动保存: 开启</span>
  </div>

  <div class="layout" id="editorLayout">
    <section class="panel">
      <h3><span>基准版本</span><input id="leftVerInput" class="ver-inline" placeholder="如 v5.3" /></h3>
      <textarea id="leftText" class="editor" placeholder="粘贴基准版本提示词..."></textarea>
    </section>
    <section class="panel">
      <h3><span>第二版本</span><input id="rightVerInput" class="ver-inline" placeholder="如 v5.4" /></h3>
      <div class="editor-wrap">
        <textarea id="rightText" class="editor with-save" placeholder="粘贴第二版本提示词..."></textarea>
        <button id="btnSaveInline" class="btn-inline-save">保存</button>
      </div>
    </section>
    <section class="panel third">
      <h3><span>第三版本</span><input id="thirdVerInput" class="ver-inline" placeholder="如 v5.5" /></h3>
      <div class="editor-wrap">
        <textarea id="thirdText" class="editor with-save" placeholder="粘贴第三个版本提示词..."></textarea>
        <button id="btnSaveThirdInline" class="btn-inline-save">保存</button>
      </div>
    </section>
  </div>

  <div class="diff-wrap">
    <div class="small" style="margin:0 0 8px 2px;">可直接在下方对比表编辑文本，修改会同步到上方版本框。</div>
    <table class="diff" id="diffTable">
      <tr><td class="hdr">左侧版本（基准）</td><td class="hdr">第二版本（对照）</td></tr>
    </table>
  </div>

  <div class="versions">
    <h4>正式版本记录</h4>
    <ul id="versionList"></ul>
  </div>

  <script>
    const KEY = "pvm-ui-state-v1";
    const editorLayout = document.getElementById("editorLayout");
    const leftText = document.getElementById("leftText");
    const rightText = document.getElementById("rightText");
    const thirdText = document.getElementById("thirdText");
    const leftVerInput = document.getElementById("leftVerInput");
    const rightVerInput = document.getElementById("rightVerInput");
    const thirdVerInput = document.getElementById("thirdVerInput");
    const majorInput = document.getElementById("majorInput");
    const minorInput = document.getElementById("minorInput");
    const adoptBaseline = document.getElementById("adoptBaseline");
    const autoVerHint = document.getElementById("autoVerHint");
    const versionList = document.getElementById("versionList");
    const diffTable = document.getElementById("diffTable");

    const state = loadState();
    leftText.value = state.leftText || "";
    rightText.value = state.rightText || "";
    thirdText.value = state.thirdText || "";
    leftVerInput.value = state.leftVer || "";
    rightVerInput.value = state.rightVer || "";
    thirdVerInput.value = state.thirdVer || "";
    setThirdEnabled(Boolean(state.thirdEnabled));
    majorInput.value = String(state.major ?? 1);
    minorInput.value = String(state.minor ?? 0);
    renderVersionHint();
    renderVersions();
    renderDiff();
    refreshServerState();

    function loadState() {
      try {
        const v = JSON.parse(localStorage.getItem(KEY) || "{}");
        return {
          leftText: v.leftText || "",
          rightText: v.rightText || "",
          thirdText: v.thirdText || "",
          leftVer: (v.leftVer === "vLeft" ? "" : (v.leftVer || "")),
          rightVer: (v.rightVer === "vRight" ? "" : (v.rightVer || "")),
          thirdVer: (v.thirdVer === "vThird" ? "" : (v.thirdVer || "")),
          thirdEnabled: Boolean(v.thirdEnabled),
          major: Number.isFinite(v.major) ? v.major : 1,
          minor: Number.isFinite(v.minor) ? v.minor : 0,
          revisionCount: Number.isFinite(v.revisionCount) ? v.revisionCount : 0,
          versions: Array.isArray(v.versions) ? v.versions : [],
        };
      } catch (_) {
        return { leftText: "", rightText: "", thirdText: "", leftVer: "", rightVer: "", thirdVer: "", thirdEnabled: false, major: 1, minor: 0, revisionCount: 0, versions: [] };
      }
    }

    function persistDraftOnly() {
      state.leftText = leftText.value;
      state.rightText = rightText.value;
      state.thirdText = thirdText.value;
      state.leftVer = leftVerInput.value;
      state.rightVer = rightVerInput.value;
      state.thirdVer = thirdVerInput.value;
      state.thirdEnabled = editorLayout.classList.contains("third-enabled");
      state.major = Number(majorInput.value || 0);
      state.minor = Number(minorInput.value || 0);
      localStorage.setItem(KEY, JSON.stringify(state));
      renderVersionHint();
    }

    function nextAutoVersion() {
      const major = Number(majorInput.value || 0);
      const minor = Number(minorInput.value || 0);
      return `v${major}.${minor}.${state.revisionCount + 1}`;
    }

    function validateVersion(v) {
      return /^v\\d+\\.\\d+\\.\\d+$/i.test(v);
    }

    function esc(s) {
      return s.replace(/[&<>]/g, ch => ({ "&":"&amp;", "<":"&lt;", ">":"&gt;" }[ch]));
    }

    function splitLines(t) {
      if (!t) return [];
      return t.split(/\\r?\\n/);
    }

    function baselineCellClass(baseline, value) {
      if (value === "" && baseline !== "") return "hatch";
      return "";
    }

    function labelOrFallback(inputValue, fallback) {
      const v = (inputValue || "").trim();
      return v || fallback;
    }

    function setThirdEnabled(enabled) {
      if (enabled) {
        editorLayout.classList.add("third-enabled");
        document.getElementById("btnToggleThird").textContent = "− 第三个版本";
        thirdText.scrollIntoView({ behavior: "smooth", block: "center" });
      } else {
        editorLayout.classList.remove("third-enabled");
        document.getElementById("btnToggleThird").textContent = "+ 第三个版本";
      }
    }

    function normalizeLineForAlign(s) {
      return (s || "").replace(/\\s+/g, "").trim();
    }

    function linesEqualForAlign(a, b) {
      if (a === b) return true;
      const at = normalizeLineForAlign(a);
      const bt = normalizeLineForAlign(b);
      if (!at || !bt) return false;
      return at === bt;
    }

    function heuristicAlignAgainstBaseline(baseLines, otherLines) {
      const rows = [];
      let i = 0, j = 0;
      while (i < baseLines.length || j < otherLines.length) {
        if (i >= baseLines.length) {
          rows.push({ base: "", other: otherLines[j++] ?? "" });
          continue;
        }
        if (j >= otherLines.length) {
          rows.push({ base: baseLines[i++] ?? "", other: "" });
          continue;
        }
        const b = baseLines[i];
        const o = otherLines[j];
        if (b === o) {
          rows.push({ base: b, other: o });
          i++; j++;
          continue;
        }
        if (b === "" && (i + 1 < baseLines.length) && baseLines[i + 1] === o) {
          rows.push({ base: b, other: "" });
          i++;
          continue;
        }
        if (o === "" && (j + 1 < otherLines.length) && otherLines[j + 1] === b) {
          rows.push({ base: "", other: o });
          j++;
          continue;
        }
        if ((j + 1 < otherLines.length) && baseLines[i] === otherLines[j + 1]) {
          rows.push({ base: "", other: o });
          j++;
          continue;
        }
        if ((i + 1 < baseLines.length) && baseLines[i + 1] === otherLines[j]) {
          rows.push({ base: b, other: "" });
          i++;
          continue;
        }
        rows.push({ base: b, other: o });
        i++; j++;
      }
      return rows;
    }

    function alignAgainstBaseline(baseLines, otherLines) {
      const m = baseLines.length;
      const n = otherLines.length;
      if (m === 0 && n === 0) return [];
      // Guardrail: large matrices fall back to heuristic for responsiveness.
      if (m * n > 400000) {
        return heuristicAlignAgainstBaseline(baseLines, otherLines);
      }
      const dp = Array.from({ length: m + 1 }, () => new Uint32Array(n + 1));
      for (let i = m - 1; i >= 0; i--) {
        for (let j = n - 1; j >= 0; j--) {
          if (linesEqualForAlign(baseLines[i], otherLines[j])) {
            dp[i][j] = dp[i + 1][j + 1] + 1;
          } else {
            dp[i][j] = Math.max(dp[i + 1][j], dp[i][j + 1]);
          }
        }
      }
      const rows = [];
      let i = 0, j = 0;
      while (i < m && j < n) {
        if (linesEqualForAlign(baseLines[i], otherLines[j])) {
          rows.push({ base: baseLines[i], other: otherLines[j] });
          i++; j++;
        } else if (dp[i + 1][j] >= dp[i][j + 1]) {
          rows.push({ base: baseLines[i], other: "" });
          i++;
        } else {
          rows.push({ base: "", other: otherLines[j] });
          j++;
        }
      }
      while (i < m) rows.push({ base: baseLines[i++], other: "" });
      while (j < n) rows.push({ base: "", other: otherLines[j++] });
      return rows;
    }

    function mergeAlignedRows(br, bt) {
      const rows = [];
      let p = 0, q = 0;
      while (p < br.length || q < bt.length) {
        const r1 = p < br.length ? br[p] : null;
        const r2 = q < bt.length ? bt[q] : null;
        if (r1 && r2 && r1.base !== "" && r2.base !== "") {
          rows.push({ base: r1.base, right: r1.other, third: r2.other });
          p++; q++;
          continue;
        }
        if (r1 && r2 && r1.base === "" && r2.base === "") {
          rows.push({ base: "", right: r1.other, third: r2.other });
          p++; q++;
          continue;
        }
        if (r1 && r1.base === "") {
          rows.push({ base: "", right: r1.other, third: "" });
          p++;
          continue;
        }
        if (r2 && r2.base === "") {
          rows.push({ base: "", right: "", third: r2.other });
          q++;
          continue;
        }
        if (r1) {
          rows.push({ base: r1.base, right: r1.other, third: "" });
          p++;
          continue;
        }
        if (r2) {
          rows.push({ base: r2.base, right: "", third: r2.other });
          q++;
        }
      }
      return rows;
    }

    function charDiffHtml(base, other) {
      if (other === "") return "";
      if (base === other) return esc(other);
      const m = base.length, n = other.length;
      if (m * n > 50000) {
        return `<span class="char-diff">${esc(other)}</span>`;
      }
      const dp = Array.from({ length: m + 1 }, () => new Uint16Array(n + 1));
      for (let i = m - 1; i >= 0; i--) {
        for (let j = n - 1; j >= 0; j--) {
          dp[i][j] = base[i] === other[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
        }
      }
      const matchIdx = new Set();
      let i = 0, j = 0;
      while (i < m && j < n) {
        if (base[i] === other[j]) {
          matchIdx.add(j);
          i++; j++;
        } else if (dp[i + 1][j] >= dp[i][j + 1]) {
          i++;
        } else {
          j++;
        }
      }
      let out = "";
      for (let k = 0; k < n; k++) {
        if (matchIdx.has(k)) {
          out += esc(other[k]);
        } else {
          out += `<span class="char-diff">${esc(other[k])}</span>`;
        }
      }
      return out;
    }

    function renderAgainstBaseline(base, value) {
      return charDiffHtml(base || "", value || "");
    }

    function renderDiff() {
      const left = splitLines(leftText.value);
      const right = splitLines(rightText.value);
      const third = splitLines(thirdText.value);
      const leftLabel = esc(labelOrFallback(leftVerInput.value, "左侧版本"));
      const rightLabel = esc(labelOrFallback(rightVerInput.value, "第二版本"));
      const thirdLabel = esc(labelOrFallback(thirdVerInput.value, "第三版本"));
      const thirdEnabled = editorLayout.classList.contains("third-enabled");
      const br = alignAgainstBaseline(left, right);
      const bt = alignAgainstBaseline(left, third);
      const rows = thirdEnabled
        ? mergeAlignedRows(br, bt)
        : br.map((r) => ({ base: r.base, right: r.other, third: "" }));
      let html = thirdEnabled
        ? `<tr><td class='hdr'>${leftLabel}（基准）</td><td class='hdr'>${rightLabel}（对照）</td><td class='hdr'>${thirdLabel}（对照）</td></tr>`
        : `<tr><td class='hdr'>${leftLabel}（基准）</td><td class='hdr'>${rightLabel}（对照）</td></tr>`;
      for (let i = 0; i < rows.length; i++) {
        const l = rows[i].base ?? "";
        const r = rows[i].right ?? "";
        const t = rows[i].third ?? "";
        const rcls = baselineCellClass(l, r);
        if (thirdEnabled) {
          const tcls = baselineCellClass(l, t);
          const lcls = l === "" && (r !== "" || t !== "") ? "hatch" : "";
          const rmark = l !== r ? "mark" : "";
          const tmark = l !== t ? "mark" : "";
          html += `<tr><td class="editable ${lcls}" data-col="left" data-idx="${i}" contenteditable="true">${esc(l)}</td><td class="editable ${rcls} ${rmark}" data-col="right" data-idx="${i}" contenteditable="true">${renderAgainstBaseline(l, r)}</td><td class="editable ${tcls} ${tmark}" data-col="third" data-idx="${i}" contenteditable="true">${renderAgainstBaseline(l, t)}</td></tr>`;
        } else {
          const lcls = l === "" && r !== "" ? "hatch" : "";
          const rmark = l !== r ? "mark" : "";
          html += `<tr><td class="editable ${lcls}" data-col="left" data-idx="${i}" contenteditable="true">${esc(l)}</td><td class="editable ${rcls} ${rmark}" data-col="right" data-idx="${i}" contenteditable="true">${renderAgainstBaseline(l, r)}</td></tr>`;
        }
      }
      diffTable.innerHTML = html;
    }

    function collectColumnFromDiff(colName) {
      const cells = Array.from(diffTable.querySelectorAll(`td[data-col="${colName}"]`));
      const lines = [];
      for (const cell of cells) {
        const idx = Number(cell.getAttribute("data-idx") || 0);
        const text = (cell.innerText || "").replace(/\\r/g, "").replace(/\\n$/, "");
        lines[idx] = text;
      }
      while (lines.length && lines[lines.length - 1] === "") lines.pop();
      return lines.join("\\n");
    }

    function syncEditorsFromDiffTable() {
      leftText.value = collectColumnFromDiff("left");
      rightText.value = collectColumnFromDiff("right");
      if (editorLayout.classList.contains("third-enabled")) {
        thirdText.value = collectColumnFromDiff("third");
      }
      persistDraftOnly();
    }

    function isSelectionInsideDiff() {
      const sel = window.getSelection();
      if (!sel || sel.rangeCount === 0) return false;
      const anchorNode = sel.anchorNode;
      const focusNode = sel.focusNode;
      return diffTable.contains(anchorNode) && diffTable.contains(focusNode);
    }

    function renderVersionHint() {
      autoVerHint.textContent = `自动版本: ${nextAutoVersion()}`;
    }

    function renderVersions() {
      if (!state.versions.length) {
        versionList.innerHTML = "<li>暂无保存记录</li>";
        return;
      }
      versionList.innerHTML = state.versions
        .slice()
        .reverse()
        .map(v => `<li><strong>${esc(v.version)}</strong> · ${esc(v.timestamp)} · ${esc(v.note || "")}</li>`)
        .join("");
    }

    async function apiPost(path, payload) {
      const resp = await fetch(path, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload || {}),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || "请求失败");
      return data;
    }

    async function refreshServerState() {
      try {
        const resp = await fetch("/api/state");
        if (!resp.ok) throw new Error("state error");
        const data = await resp.json();
        const meta = data.meta || {};
        state.revisionCount = Number(meta.revision_count || 0);
        majorInput.value = String(Number((meta.major ?? majorInput.value) || 1));
        minorInput.value = String(Number((meta.minor ?? minorInput.value) || 0));
        const idx = Array.isArray(data.index) ? data.index : [];
        state.versions = idx.map(v => ({
          version: v.version,
          timestamp: v.timestamp,
          note: v.note || "",
        }));
        localStorage.setItem(KEY, JSON.stringify(state));
        renderVersionHint();
        renderVersions();
      } catch (err) {
        console.warn(err);
      }
    }

    document.getElementById("btnToggleThird").addEventListener("click", () => {
      setThirdEnabled(!editorLayout.classList.contains("third-enabled"));
      persistDraftOnly();
      renderDiff();
    });
    leftText.addEventListener("input", () => { persistDraftOnly(); renderDiff(); });
    rightText.addEventListener("input", () => { persistDraftOnly(); renderDiff(); });
    thirdText.addEventListener("input", () => { persistDraftOnly(); renderDiff(); });
    leftVerInput.addEventListener("input", () => { persistDraftOnly(); renderDiff(); });
    rightVerInput.addEventListener("input", () => { persistDraftOnly(); renderDiff(); });
    thirdVerInput.addEventListener("input", () => { persistDraftOnly(); renderDiff(); });
    majorInput.addEventListener("input", persistDraftOnly);
    minorInput.addEventListener("input", persistDraftOnly);
    diffTable.addEventListener("input", (e) => {
      const cell = e.target;
      if (!(cell instanceof HTMLElement)) return;
      if (!cell.hasAttribute("data-col")) return;
      syncEditorsFromDiffTable();
    });
    diffTable.addEventListener("keydown", (e) => {
      if (!(e instanceof KeyboardEvent)) return;
      if (e.key !== "Delete" && e.key !== "Backspace") return;
      const sel = window.getSelection();
      if (!sel || sel.isCollapsed) return;
      if (!isSelectionInsideDiff()) return;
      e.preventDefault();
      try {
        document.execCommand("delete");
      } catch (_) {
        const r = sel.getRangeAt(0);
        r.deleteContents();
      }
      syncEditorsFromDiffTable();
    });

    async function saveByContent(content, versionLabel) {
      if (!content.trim()) {
        alert("当前提示词为空，无法保存。");
        return;
      }
      try {
        const res = await apiPost("/api/save", {
          content,
          version_label: versionLabel,
          version: validateVersion(versionLabel) ? versionLabel : null,
          adopt_baseline: Boolean(adoptBaseline.checked),
        });
        alert(res.message || "保存成功");
        await refreshServerState();
      } catch (err) {
        alert(err.message || "保存失败");
      }
    }

    document.getElementById("btnSaveInline").addEventListener("click", () => {
      const versionLabel = rightVerInput.value.trim() || "第二版本";
      saveByContent(rightText.value, versionLabel);
    });

    document.getElementById("btnSaveThirdInline").addEventListener("click", () => {
      const versionLabel = thirdVerInput.value.trim() || "第三版本";
      saveByContent(thirdText.value, versionLabel);
    });

    document.getElementById("btnApplyBaseline").addEventListener("click", async () => {
      try {
        await apiPost("/api/meta-set", {
          major: Number(majorInput.value || 0),
          minor: Number(minorInput.value || 0),
        });
        await refreshServerState();
        alert("已更新主/次版本基线");
      } catch (err) {
        alert(err.message || "更新失败");
      }
    });

    state.versions = state.versions || [];
    if (state.revisionCount == null) state.revisionCount = 0;
    setInterval(persistDraftOnly, 2000);
  </script>
</body>
</html>
"""


def _slugify_filename(text: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9._-]+", "-", text.strip())
    s = s.strip("-._")
    return s or "right-version"


def save_ui_content(
    root: Path,
    content: str,
    version_label: str,
    version_override: str | None,
    adopt_baseline: bool,
) -> dict[str, Any]:
    store, meta_before, index_before = load_meta_index(root)
    safe_name = _slugify_filename(version_label)
    target_file = store / "ui" / "saved" / f"{safe_name}.txt"
    _write_text(target_file, content)
    old_count = len(index_before)
    old_last = meta_before.get("last_version")
    cmd_save(
        root=root,
        file_path=target_file,
        mode="manual",
        note=version_label,
        version_override=version_override,
        adopt_baseline_from_version=adopt_baseline,
        quiet=True,
    )
    _, meta_after, index_after = load_meta_index(root)
    if len(index_after) == old_count:
        return {
            "status": "skipped",
            "version": old_last,
            "message": "内容无变化，未生成新版本。",
        }
    last = index_after[-1]
    return {
        "status": "saved",
        "version": last["version"],
        "save_path": str(target_file),
        "message": f"已保存 {last['version']}（{version_label}） -> {target_file}",
    }


def _make_ui_handler(root: Path) -> type[BaseHTTPRequestHandler]:
    class UIHandler(BaseHTTPRequestHandler):
        def _send_json(self, payload: Any, status: int = 200) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_html(self, body: str, status: int = 200) -> None:
            data = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A003
            return

        def do_GET(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if path == "/" or path == "/index.html":
                self._send_html(build_interactive_ui_html())
                return
            if path == "/api/state":
                _, meta, index = load_meta_index(root)
                self._send_json({"meta": meta, "index": index})
                return
            self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            try:
                raw_len = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                raw_len = 0
            body = self.rfile.read(raw_len) if raw_len > 0 else b"{}"
            try:
                data = json.loads(body.decode("utf-8"))
            except json.JSONDecodeError:
                self._send_json({"error": "Invalid JSON body"}, status=HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/save":
                content = str(data.get("content", ""))
                if not content.strip():
                    self._send_json({"error": "content is empty"}, status=HTTPStatus.BAD_REQUEST)
                    return
                version_label = str(data.get("version_label", "")).strip() or "第二版本"
                version_raw = data.get("version")
                version_override = None if version_raw in (None, "") else str(version_raw)
                if version_override and not parse_optional_version(version_override):
                    self._send_json({"error": "version must match vX.Y.Z"}, status=HTTPStatus.BAD_REQUEST)
                    return
                adopt = bool(data.get("adopt_baseline", False))
                try:
                    result = save_ui_content(
                        root=root,
                        content=content,
                        version_label=version_label,
                        version_override=version_override,
                        adopt_baseline=adopt,
                    )
                except SystemExit as exc:
                    self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
                    return
                self._send_json(result)
                return

            if path == "/api/meta-set":
                major = data.get("major")
                minor = data.get("minor")
                if major is None and minor is None:
                    self._send_json({"error": "major and/or minor required"}, status=HTTPStatus.BAD_REQUEST)
                    return
                try:
                    cmd_meta_set(root, int(major) if major is not None else None, int(minor) if minor is not None else None)
                except Exception as exc:  # noqa: BLE001
                    self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
                    return
                self._send_json({"status": "ok", "message": "baseline updated"})
                return

            self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)

    return UIHandler


def cmd_ui(root: Path, host: str, port: int, no_open: bool) -> None:
    ensure_store(root)
    handler = _make_ui_handler(root)
    server = ThreadingHTTPServer((host, port), handler)
    url = f"http://{host}:{port}/"
    print(f"UI server running at {url}")
    if not no_open:
        webbrowser.open(url)
        print("Opened UI in default browser.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nUI server stopped.")
    finally:
        server.server_close()


def cmd_diff(root: Path, v_from: str, v_to: str, fmt: str, out: Path | None) -> None:
    store, _, index = load_meta_index(root)
    a = _load_snapshot_by_version(store, index, v_from).splitlines(keepends=True)
    b = _load_snapshot_by_version(store, index, v_to).splitlines(keepends=True)
    if fmt == "html":
        html_doc = build_html_diff(v_from, v_to, a, b)
        target = out or (store / "diffs" / f"{v_from}__{v_to}.html")
        _write_text(target, html_doc)
        print(f"Wrote {target}")
    elif fmt == "ansi":
        for kind, left, right in side_by_side_rows(a, b):
            print(_ansi_row(kind, left, right))
    else:
        raise SystemExit("Unknown format (use html|ansi)")


def cmd_meta_set(root: Path, major: int | None, minor: int | None) -> None:
    store, meta, _ = load_meta_index(root)
    if major is not None:
        meta["major"] = int(major)
    if minor is not None:
        meta["minor"] = int(minor)
    meta["updated_at"] = _utc_now_iso()
    _save_json(store / "meta.json", meta)
    print(f"Updated meta: major={meta['major']} minor={meta['minor']}")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Prompt version manager")
    p.add_argument("--root", type=Path, default=Path.cwd(), help="Project root (default: cwd)")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("init", help="Create .prompt_versions/")
    sp.set_defaults(func=lambda a: cmd_init(a.root))

    sp = sub.add_parser("save", help="Save a new version snapshot")
    sp.add_argument("--file", type=Path, required=True)
    sp.add_argument("--mode", choices=["manual", "auto"], default="manual")
    sp.add_argument("--note", default=None)
    sp.add_argument("--version", dest="version_override", default=None, help="Override auto version, e.g. v2.0.0")
    sp.add_argument(
        "--adopt-baseline",
        action="store_true",
        help="When --version looks like vX.Y.Z, also set meta.major/minor to X/Y",
    )

    def _save(a):
        return cmd_save(
            a.root,
            a.file,
            a.mode,
            a.note,
            a.version_override,
            adopt_baseline_from_version=a.adopt_baseline,
        )

    sp.set_defaults(func=_save)

    sp = sub.add_parser("autosave", help="Poll file and auto-save on change")
    sp.add_argument("--file", type=Path, required=True)
    sp.add_argument("--interval", type=float, default=2.0)

    def _autosave(a):
        return cmd_autosave(a.root, a.file, a.interval)

    sp.set_defaults(func=_autosave)

    sp = sub.add_parser("list", help="List versions")
    sp.set_defaults(func=lambda a: cmd_list(a.root))

    sp = sub.add_parser("diff", help="Visual diff between two versions")
    sp.add_argument("--from", dest="v_from", required=True)
    sp.add_argument("--to", dest="v_to", required=True)
    sp.add_argument("--format", choices=["html", "ansi"], default="html")
    sp.add_argument("--out", type=Path, default=None)

    def _diff(a):
        return cmd_diff(a.root, a.v_from, a.v_to, a.format, a.out)

    sp.set_defaults(func=_diff)

    sp = sub.add_parser("meta-set", help="Adjust major/minor for future auto versions")
    sp.add_argument("--major", type=int, default=None)
    sp.add_argument("--minor", type=int, default=None)

    def _meta(a):
        if a.major is None and a.minor is None:
            raise SystemExit("Provide --major and/or --minor")
        return cmd_meta_set(a.root, a.major, a.minor)

    sp.set_defaults(func=_meta)

    sp = sub.add_parser("ui", help="Start interactive web UI server with left/right prompt inputs")
    sp.add_argument("--host", default="127.0.0.1", help="Host to bind (default: 127.0.0.1)")
    sp.add_argument("--port", type=int, default=8765, help="Port to bind (default: 8765)")
    sp.add_argument("--no-open", action="store_true", help="Do not auto-open browser")

    def _ui(a):
        return cmd_ui(a.root, a.host, a.port, a.no_open)

    sp.set_defaults(func=_ui)

    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    args.func(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
