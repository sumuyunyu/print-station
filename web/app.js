/* 批量打印工作台 · 前端 */
(function () {
  "use strict";

  const S = {
    printers: [],
    systemDefault: "",
    papers: [],
    paperCache: {},     // printer -> 驱动纸张表
    papersFor: "",      // 当前纸张表属于哪台打印机
    presets: [],
    defaultId: "",
    activeId: "",
    files: [],
    draft: null,
    job: null,
    jobClock: null,        // 计时锚点 {elapsed, at}，进行中按整秒步进，结束时用服务端精确值
    pollTimer: null,
    pollGen: 0,
    capsCache: {},
    logShown: 0,
    previewPage: 1,
    previewPages: 1,
    lastDir: "",
    sort: { key: "", dir: 1 },     // 待打印列表排序：空 key = 加入顺序
    printed: {},                   // fileKey -> {count,last,lastText,preset}
    defaultDir: "",
    autoLoadDir: true,
    history: [],
    histKeyword: "",
    histFilter: "all",
    histOpen: new Set(),
    tab: "work",
    presetWidth: 372,
    presetCompact: false,
    presetCollapsed: false,
    guideSeen: false,
    session: { count: 0, ts: 0, timeText: "" },
    version: "",
    versionText: "",
    _sessionTimer: null,
    sessionDirty: false,   // 只有用户实际动过清单才覆盖"上次清单"，避免空页面把已存的冲掉
  };

  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  function toast(msg, isErr) {
    const t = $("toast");
    t.textContent = msg;
    t.className = "show" + (isErr ? " err" : "");
    clearTimeout(t._tm);
    t._tm = setTimeout(() => { t.className = ""; }, 2600);
  }

  async function post(path, body) {
    const r = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
    });
    let data;
    try { data = await r.json(); } catch (e) { throw new Error("服务返回异常 (" + r.status + ")"); }
    if (!r.ok || data.ok === false) throw new Error(data.error || ("请求失败 " + r.status));
    return data;
  }

  async function get(path) {
    const r = await fetch(path);
    const data = await r.json();
    if (!r.ok || data.ok === false) throw new Error(data.error || ("请求失败 " + r.status));
    return data;
  }

  /* ---------------- 状态加载 ---------------- */
  async function loadState() {
    const d = await get("/api/state");
    S.printers = d.printers || [];
    S.systemDefault = d.systemDefault || "";
    S.papers = d.papers || ["A4"];
    S.presets = d.presets || [];
    S.defaultId = d.defaultId || "";
    S.defaultDir = d.defaultDir || "";
    S.autoLoadDir = d.autoLoadDir !== false;
    S.printed = d.printed || {};
    S.session = d.session || { count: 0, ts: 0, timeText: "" };
    S.update = d.update || S.update;
    S.version = d.version || "";
    S.versionText = d.versionText || "";
    S.presetWidth = d.presetWidth || 372;
    S.presetCompact = !!d.presetCompact;
    S.presetCollapsed = !!d.presetCollapsed;
    S.guideSeen = !!d.guideSeen;
    if (!S.activeId || !S.presets.some((p) => p.id === S.activeId)) {
      S.activeId = S.defaultId || (S.presets[0] && S.presets[0].id) || "";
    }
    $("printerHint").textContent = S.systemDefault
      ? "系统默认打印机：" + S.systemDefault
      : "未找到打印机";
    if (S.version) {
      $("brandSub").textContent = "Batch Print Station · v" + S.version;
      document.title = "批量打印工作台 v" + S.version;
    }
    applyPresetLayout();
    setHistBadge(d.historyCount);
    renderPresets();
    renderSummary();
    refreshRestoreButton();
    paintVersionPill(S.update);
    autoCheckUpdate();
  }

  /* ---------------- 上次清单 ---------------- */
  function refreshRestoreButton() {
    const btn = $("btnRestore");
    if (!btn) return;
    const n = (S.session && S.session.count) || 0;
    if (n > 0 && !S.files.length) {
      btn.hidden = false;
      btn.textContent = "⟲ 恢复上次清单 (" + n + ")";
      btn.title = "上次关闭时还有 " + n + " 个文件" +
        (S.session.timeText ? "（" + S.session.timeText + "）" : "") +
        "，点一下原样恢复（含勾选状态与各自预设）";
    } else {
      btn.hidden = true;
    }
  }

  async function restoreSession() {
    if (STORE_LOCKED()) { toast("已有任务在进行中，稍后再试", true); return; }
    try {
      const d = await post("/api/session/restore", {});
      const sess = d.session || {};
      const saved = sess.files || [];
      if (!saved.length) { toast("上次没有可恢复的清单"); refreshRestoreButton(); return; }
      const info = await post("/api/files", { paths: saved.map((x) => x.path), deep: true });
      const byPath = {};
      (info.files || []).forEach((f) => { byPath[String(f.path).toLowerCase()] = f; });
      const list = [];
      saved.forEach((x) => {
        const f = byPath[String(x.path).toLowerCase()];
        if (!f) return;
        f.checked = x.checked !== false;
        if (x.displayName) f.displayName = x.displayName;
        if (x.presetId && S.presets.some((p) => p.id === x.presetId)) f.presetId = x.presetId;
        if (x.override && typeof x.override === "object") f.override = x.override;
        list.push(f);
      });
      if (!list.length) { toast("上次清单里的文件都已不存在", true); return; }
      S.files = [];
      addFiles(list, false, true);
      if (sess.activeId && S.presets.some((p) => p.id === sess.activeId)) {
        S.activeId = sess.activeId;
        renderPresets();
      }
      const missing = saved.length - list.length;
      toast("已恢复 " + list.length + " 个文件" + (missing ? "（" + missing + " 个已找不到）" : ""), missing > 0);
      $("scanInfo").textContent = "上次清单：" + (sess.timeText || "");
      refreshRestoreButton();
    } catch (e) { toast(e.message, true); }
  }

  function saveSessionSoon(dirty) {
    if (dirty !== false) S.sessionDirty = true;
    clearTimeout(S._sessionTimer);
    S._sessionTimer = setTimeout(saveSession, 800);
  }

  async function saveSession() {
    // 还没真正动过清单（例如刚打开、还没点恢复）就别用空列表把上次的覆盖掉
    if (!S.files.length && !S.sessionDirty) return;
    try {
      const files = S.files.map((f) => {
        const item = {
          path: f.path,
          checked: !!f.checked,
          displayName: f.displayName || "",
          presetId: f.presetId || "",
        };
        if (f.override) item.override = f.override;
        return item;
      });
      const d = await post("/api/session", { files, activeId: S.activeId });
      S.session = d.session || S.session;
    } catch (e) { /* 存不上不影响打印 */ }
  }

  /* ---------------- 已打印标记 ---------------- */
  function fileKey(f) {
    if (!f) return "";
    if (f.key) return f.key;
    const p = String(f.path || "").toLowerCase();
    return p + "|" + (parseInt(f.size, 10) || 0);
  }

  function printedInfo(f) {
    const k = fileKey(f);
    return (k && S.printed[k]) || null;
  }

  function printedTag(f, compact) {
    const info = printedInfo(f);
    if (!info) return "";
    const times = info.count > 1 ? " ×" + info.count : "";
    const tip = "已打印" + (info.count > 1 ? " " + info.count + " 次" : "") +
      (info.lastText ? "\n最近：" + info.lastText : "") +
      (info.preset ? "\n预设：" + info.preset : "");
    return '<span class="printed-tag' + (compact ? " compact" : "") + '" title="' + esc(tip) + '">✓ 已打印' + times + "</span>";
  }

  /* ---------------- 文件 ---------------- */
  function kindLabel(kind) {
    return { pdf: "PDF", word: "DOC", excel: "XLS", ppt: "PPT", image: "IMG", archive: "压缩" }[kind] || "?";
  }

  /* 每个文件自己的预设：默认跟随当前选中预设，直接显示实际会用的预设名 */
  function presetSelectHtml(f) {
    const cur = f.presetId || "";
    const base = activePreset();
    const own = cur ? S.presets.find((p) => p.id === cur) : null;
    const baseName = base ? presetName(base) : "";
    const following = baseName ? "跟随：" + baseName : "跟随当前预设";
    const opts = ['<option value="">' + esc(following) + "</option>"];
    orderedPresets().forEach((p) => {
      opts.push('<option value="' + esc(p.id) + '"' + (p.id === cur ? " selected" : "") + ">" +
        esc(presetName(p)) + "</option>");
    });
    if (cur && !own) {
      opts.push('<option value="' + esc(cur) + '" selected>（已删除的预设）</option>');
    }
    const tip = cur
      ? "这个文件单独用：" + presetName(own || { name: "（预设已删除）" })
      : "跟随当前预设" + (baseName ? "：" + baseName : "") + "\n点这里可以给这个文件单独换一套";
    return '<select class="fp-select' + (cur ? " on" : "") + '" data-role="fp" title="' +
      esc(tip) + '">' + opts.join("") + "</select>";
  }

  /* ---------------- 单个文件的参数调整 ---------------- */
  const ORIENT_TEXT = { portrait: "纵向", landscape: "横向", auto: "自动" };
  const DUPLEX_TEXT = { simplex: "单面", long: "双面长边", short: "双面短边" };
  const RANGE_TEXT = { all: "全部页", odd: "仅奇数页", even: "仅偶数页", custom: "自定义" };

  function basePresetFor() {
    return activePreset() || {};
  }

  function effectivePreset(f) {
    const base = basePresetFor();
    const p = Object.assign({}, base);
    if (f && f.override) Object.assign(p, f.override);
    if (!p.name) p.name = "未命名";
    return p;
  }

  function overrideSummary(f) {
    const base = basePresetFor();
    const ov = (f && f.override) || null;
    if (!ov) return [];
    const out = [];
    if (ov.paper && ov.paper !== base.paper) out.push("纸张 " + ov.paper);
    if (ov.orientation && ov.orientation !== base.orientation) out.push("方向 " + (ORIENT_TEXT[ov.orientation] || ov.orientation));
    if (ov.duplex && ov.duplex !== base.duplex) out.push(DUPLEX_TEXT[ov.duplex] || ov.duplex);
    if (ov.color && ov.color !== base.color) out.push(ov.color === "color" ? "彩色" : "黑白");
    if (ov.copies && Number(ov.copies) !== Number(base.copies || 1)) out.push(ov.copies + " 份");
    if (ov.quality && ov.quality !== base.quality) out.push("质量 " + ov.quality);
    if (ov.fit && ov.fit !== base.fit) out.push(ov.fit === "fit" ? "适应纸张" : "原始尺寸");
    if (ov.pageRange && ov.pageRange !== base.pageRange) {
      out.push("页码 " + (ov.pageRange === "custom" ? (ov.pageRangeText || "自定义") : (RANGE_TEXT[ov.pageRange] || ov.pageRange)));
    } else if (ov.pageRange === "custom" && ov.pageRangeText && ov.pageRangeText !== base.pageRangeText) {
      out.push("页码 " + ov.pageRangeText);
    }
    return out;
  }

  function tuneCell(f) {
    const sum = overrideSummary(f);
    const tip = sum.length ? "已单独调整：" + sum.join(" · ") + "\n点这里继续改" : "单独调整这个文件的纸张/方向/页数…";
    return '<button type="button" class="tune-btn' + (sum.length ? " on" : "") + '" data-role="tune" title="' +
      esc(tip) + '">✎</button>';
  }

  /* ---------------- 打印份数（列表里直接改，等同单独调整里的份数） ---------------- */
  function basePresetForFile(f) {
    if (f && f.presetId) {
      const own = S.presets.find((p) => p.id === f.presetId);
      if (own) return own;
    }
    return basePresetFor();
  }

  function copiesOfPreset(p) {
    const n = parseInt(p && p.copies, 10);
    return Number.isFinite(n) ? Math.max(1, Math.min(999, n)) : 1;
  }

  function effectiveCopies(f) {
    const hasOv = f && f.override && f.override.copies != null;
    return copiesOfPreset(hasOv ? f.override : basePresetForFile(f));
  }

  function copiesOverridden(f) {
    if (!f || !f.override || f.override.copies == null) return false;
    return copiesOfPreset(f.override) !== copiesOfPreset(basePresetForFile(f));
  }

  function copiesCell(f) {
    const n = effectiveCopies(f);
    const base = basePresetForFile(f);
    const baseN = copiesOfPreset(base);
    const isOv = copiesOverridden(f);
    const baseName = base && base.name ? "预设「" + base.name + "」" : "当前预设";
    const tip = isOv
      ? "这个文件单独打印 " + n + " 份（" + baseName + "是 " + baseN + " 份）\n点数字直接改，改回 " + baseN + " 即恢复跟随预设"
      : "打印份数：" + n + " 份\n点数字直接改，只影响这个文件（等同于单独调整里的份数）";
    return '<span class="copies-edit"><input class="copies-inp' + (isOv ? " on" : "") +
      '" type="number" min="1" max="999" step="1" inputmode="numeric" data-role="copies" value="' + n +
      '" title="' + esc(tip) + '" aria-label="打印份数"><span class="copies-unit">份</span></span>';
  }

  function setFileCopies(i, n) {
    const f = S.files[i];
    if (!f) return false;
    const baseN = copiesOfPreset(basePresetForFile(f));
    const cur = Object.assign({}, f.override || {});
    if (n === baseN && Object.keys(cur).every((k) => k === "copies")) {
      delete f.override;
    } else {
      cur.copies = n;
      f.override = cur;
    }
    renderFiles();
    renderSummary();
    saveSessionSoon();
    return true;
  }

  async function openFileDialog(i) {
    const f = S.files[i];
    if (!f) return;
    const base = basePresetFor();
    const eff = effectivePreset(f);
    S.fileDraft = { index: i };
    $("fileDlgSub").textContent = "· " + (f.displayName || f.name);
    $("gCopies").value = eff.copies || 1;
    $("gQuality").value = eff.quality || "high";
    $("gFit").value = eff.fit || "fit";
    $("gPageRange").value = eff.pageRange || "all";
    $("gPageRangeText").value = eff.pageRangeText || "";
    syncPageRangeBox("gPageRange", "gPageRangeBox");
    segSet("gOrientation", eff.orientation || "portrait");
    segSet("gDuplex", eff.duplex || "simplex");
    segSet("gColor", eff.color || "mono");
    $("gReset").disabled = !f.override;
    $("gReset").title = f.override ? "清掉这个文件的单独设置，回到跟随预设「" + (base.name || "") + "」" : "当前就是跟随预设";
    $("gPaper").innerHTML = '<option value="">正在读取纸张…</option>';
    $("fileDlg").showModal();
    const printer = eff.printer || base.printer || S.systemDefault ||
      (S.printers[0] && S.printers[0].name) || "";
    try { await loadPapers(printer); } catch (e) { /* 读不到就按预设纸张显示 */ }
    fillPaperOptions(eff.paper || "A4", printer, "gPaper", "gPaperHint");
  }

  function saveFileOverride() {
    if (!S.fileDraft) return;
    const f = S.files[S.fileDraft.index];
    if (!f) { $("fileDlg").close(); return; }
    const base = basePresetFor();
    const paperSel = $("gPaper");
    const opt = paperSel.selectedOptions && paperSel.selectedOptions[0];
    const pageRange = $("gPageRange").value;
    const pageRangeText = $("gPageRangeText").value.trim();
    if (pageRange === "custom" && !parsePageText(pageRangeText)) {
      toast("自定义页码看不懂，写成 1-3 或 1-3,5,8-10 这样", true);
      $("gPageRangeText").focus();
      return;
    }
    f.override = {
      name: base.name || "单文件调整",
      printer: paperSel ? (base.printer || "") : "",
      paper: paperSel.value || base.paper || "A4",
      paperId: parseInt((opt && opt.dataset && opt.dataset.id) || "0", 10) || 0,
      orientation: segOn("gOrientation") || "portrait",
      duplex: segOn("gDuplex") || "simplex",
      color: segOn("gColor") || "mono",
      copies: Math.max(1, Math.min(999, parseInt($("gCopies").value, 10) || 1)),
      quality: $("gQuality").value,
      fit: $("gFit").value,
      pageRange,
      pageRangeText: pageRange === "custom" ? pageRangeText : "",
    };
    $("fileDlg").close();
    renderFiles();
    renderSummary();
    saveSessionSoon();
    const sum = overrideSummary(f);
    toast(sum.length ? "已单独调整：" + sum.join(" · ") : "这个文件与预设一致");
  }

  function resetFileOverride() {
    if (!S.fileDraft) return;
    const f = S.files[S.fileDraft.index];
    if (f) {
      delete f.override;
      renderFiles();
      renderSummary();
      saveSessionSoon();
    }
    $("fileDlg").close();
    toast("已恢复为跟随预设");
  }

  function renderFiles() {
    const box = $("fileList");
    $("fileCount").textContent = S.files.length;
    if (!S.files.length) {
      box.innerHTML = '<div class="empty" id="emptyHint" title="双击打开目录浏览">' +
        '<div class="big">🗂</div>' +
        '<div class="empty-main">双击这里打开目录浏览</div>' +
        '<div class="empty-sub">也可以把 PDF / Word / Excel / PPT / 图片直接拖进来，加入打印序列</div>' +
        '</div>';
      renderSummary();
      return;
    }
    const rows = sortedIndexes().map((i) => {
      const f = S.files[i];
      const pages = f.pages == null ? '<span style="color:#aab3c2">待转换</span>' : f.pages;
      const label = f.displayName || f.name;
      const where = f.displayName ? "拖入" : shortDir(f.dir);
      return '<tr class="' + (f.checked ? "selected" : "") + '" data-i="' + i + '">' +
        '<td class="col-check"><input type="checkbox" data-role="chk" ' + (f.checked ? "checked" : "") + '></td>' +
        '<td><div class="fname"><span class="kind-tag kind-' + esc(f.kind) + '">' + kindLabel(f.kind) + '</span>' +
        '<span class="txt" title="' + esc(label) + '">' + esc(label) + printedTag(f) +
        '<span class="sub"> · ' + esc(where) + '</span></span></div></td>' +
        '<td class="col-copies">' + copiesCell(f) + '</td>' +
        '<td class="num col-pages">' + pages + '</td>' +
        '<td class="num">' + esc(f.sizeText) + '</td>' +
        '<td class="col-preset">' + presetSelectHtml(f) + '</td>' +
        '<td class="col-tune">' + tuneCell(f) + '</td>' +
        '<td class="num"><button class="ghost tiny locate-btn" data-role="locate" title="在资源管理器中打开">定位</button></td>' +
        '</tr>';
    }).join("");
    box.innerHTML =
      '<table class="files"><thead><tr>' +
      '<th class="col-check"></th>' +
      '<th data-sort="name" class="sortable">文件名' + sortArrow("name") + '</th>' +
      '<th class="col-copies" title="打印份数：点数字直接改，只影响这个文件">份数</th>' +
      '<th data-sort="pages" class="sortable" style="text-align:right">页数' + sortArrow("pages") + '</th>' +
      '<th data-sort="size" class="sortable" style="text-align:right">大小' + sortArrow("size") + '</th>' +
      '<th class="col-preset">打印预设</th>' +
      '<th class="col-tune" title="单独调整这个文件的打印参数">调整</th>' +
      '<th style="width:56px"></th>' +
      '</tr></thead><tbody>' + rows + '</tbody></table>';

    box.querySelectorAll("th[data-sort]").forEach((th) => {
      th.addEventListener("click", () => toggleSort(th.dataset.sort));
    });

    box.querySelectorAll("tr[data-i]").forEach((tr) => {
      const i = +tr.dataset.i;
      const chk = tr.querySelector('input[data-role="chk"]');
      chk.addEventListener("change", () => {
        S.files[i].checked = chk.checked;
        tr.classList.toggle("selected", chk.checked);
        syncCheckAll();
        renderSummary();
        saveSessionSoon();
      });
      const fp = tr.querySelector('select[data-role="fp"]');
      if (fp) {
        fp.addEventListener("click", (ev) => ev.stopPropagation());
        fp.addEventListener("change", () => {
          S.files[i].presetId = fp.value || "";
          fp.classList.toggle("on", !!fp.value);
          renderSummary();
          saveSessionSoon();
        });
      }
      const loc = tr.querySelector('button[data-role="locate"]');
      loc.addEventListener("click", (ev) => {
        ev.stopPropagation();
        post("/api/open-folder", { path: S.files[i].path }).catch((e) => toast(e.message, true));
      });
      const tune = tr.querySelector('button[data-role="tune"]');
      if (tune) {
        tune.addEventListener("click", (ev) => {
          ev.stopPropagation();
          openFileDialog(i);
        });
      }
      const cp = tr.querySelector('input[data-role="copies"]');
      if (cp) {
        const orig = effectiveCopies(S.files[i]);
        cp.dataset.orig = String(orig);
        const stop = (ev) => ev.stopPropagation();
        cp.addEventListener("click", stop);
        cp.addEventListener("dblclick", stop);
        cp.addEventListener("mousedown", stop);
        // 滚轮在数字框上只滚列表，不误改份数
        cp.addEventListener("wheel", (ev) => {
          if (document.activeElement === cp) {
            ev.preventDefault();
            cp.blur();
          }
        }, { passive: false });
        cp.addEventListener("keydown", (ev) => {
          if (ev.key === "Enter") { ev.preventDefault(); cp.blur(); }
          else if (ev.key === "Escape") { cp.value = cp.dataset.orig; cp.blur(); }
        });
        cp.addEventListener("change", () => {
          const raw = cp.value.trim();
          const n = Number(raw);
          if (!raw || !Number.isFinite(n) || Math.floor(n) !== n || n < 1 || n > 999) {
            toast("份数请填 1–999 的整数", true);
            cp.value = cp.dataset.orig;
            return;
          }
          if (n === Number(cp.dataset.orig)) { cp.value = String(n); return; }
          setFileCopies(i, n);
          const f2 = S.files[i];
          if (copiesOverridden(f2)) {
            toast("这个文件单独打印 " + n + " 份");
          } else {
            toast("份数已跟随预设（" + copiesOfPreset(basePresetForFile(f2)) + " 份）");
          }
        });
      }
    });
    syncCheckAll();
    renderSummary();
  }

  /* ---------------- 排序（待打印列表） ---------------- */
  function cmpText(a, b) {
    return String(a || "").localeCompare(String(b || ""), "zh", { numeric: true, sensitivity: "base" });
  }

  function sortedIndexes() {
    const arr = S.files.map((f, i) => ({ f, i }));
    const key = S.sort.key;
    if (!key) return arr.map((x) => x.i);
    const dir = S.sort.dir;
    arr.sort((a, b) => {
      let r = 0;
      if (key === "name") {
        r = cmpText(a.f.displayName || a.f.name, b.f.displayName || b.f.name);
      } else if (key === "pages") {
        const pa = a.f.pages, pb = b.f.pages;
        // 还没转换的排在最后，不随升降序翻转
        if (pa == null && pb == null) r = 0;
        else if (pa == null) return 1;
        else if (pb == null) return -1;
        else r = pa - pb;
      } else if (key === "size") {
        r = (a.f.size || 0) - (b.f.size || 0);
      }
      if (!r) return a.i - b.i;   // 稳定：同值保持加入顺序
      return r * dir;
    });
    return arr.map((x) => x.i);
  }

  function sortArrow(key) {
    if (S.sort.key !== key) return '<i class="sort-ico">⇅</i>';
    return '<i class="sort-ico on">' + (S.sort.dir > 0 ? "↑" : "↓") + "</i>";
  }

  function toggleSort(key) {
    if (S.sort.key !== key) {
      S.sort = { key, dir: 1 };
    } else if (S.sort.dir > 0) {
      S.sort = { key, dir: -1 };
    } else {
      S.sort = { key: "", dir: 1 };   // 第三次点回到加入顺序
    }
    renderFiles();
    const label = { "": "加入顺序", name: "文件名", pages: "页数", size: "文件大小" }[S.sort.key];
    toast("排序：" + label + (S.sort.key ? (S.sort.dir > 0 ? " ↑ 升序" : " ↓ 降序") : ""));
  }

  function shortDir(dir) {
    if (!dir) return "";
    const parts = String(dir).replace(/[\\/]+$/, "").split(/[\\/]+/).filter(Boolean);
    if (parts.length <= 3) return dir;
    return "…\\" + parts.slice(-2).join("\\");
  }

  function syncCheckAll() {
    const all = S.files.length > 0 && S.files.every((f) => f.checked);
    $("chkAll").checked = all;
  }

  function addFiles(list, replace, keepOrder) {
    const next = replace ? [] : S.files.slice();
    const idx = new Map(next.map((f, i) => [String(f.path).toLowerCase(), i]));
    (list || []).forEach((f) => {
      const k = String(f.path).toLowerCase();
      const chk = f.checked === undefined ? true : !!f.checked;
      if (idx.has(k)) {
        next[idx.get(k)] = Object.assign({}, next[idx.get(k)], f, { checked: chk });
      } else {
        idx.set(k, next.length);
        next.push(Object.assign({}, f, { checked: chk }));
      }
    });
    if (!keepOrder) next.sort((a, b) => a.path.localeCompare(b.path, "zh"));
    S.files = next;
    renderFiles();
    refreshRestoreButton();
    saveSessionSoon();
  }

  /* ---------------- 拖入文件 ---------------- */
  const EXT_OK = /\.(pdf|docx?|docm|dotx?|rtf|odt|wps|wpt|xlsx?|xlsm|xlsb|xltx?|ods|et|pptx?|pptm|ppsx?|potx?|odp|dps|jpe?g|png|bmp|tiff?|gif|webp)$/i;
  const EXT_ARC = /\.(zip|7z|rar|tar|gz|tgz|bz2|xz)$/i;

  function hasFiles(ev) {
    const t = ev.dataTransfer && ev.dataTransfer.types;
    return !!t && Array.prototype.indexOf.call(t, "Files") >= 0;
  }

  async function uploadOne(file) {
    const r = await fetch("/api/upload?name=" + encodeURIComponent(file.name), {
      method: "POST",
      headers: { "Content-Type": "application/octet-stream" },
      body: file,
    });
    let d;
    try { d = await r.json(); } catch (e) { throw new Error("服务返回异常 (" + r.status + ")"); }
    if (!r.ok || d.ok === false) throw new Error(d.error || ("上传失败 " + r.status));
    return d.file;
  }

  async function handleDroppedFiles(fileList) {
    const all = Array.from(fileList || []);
    if (!all.length) return;
    const arcs = all.filter((f) => EXT_ARC.test(f.name));
    const use = all.filter((f) => !EXT_ARC.test(f.name) && EXT_OK.test(f.name));
    const skip = all.length - arcs.length - use.length;

    const added = [];
    let i = 0;
    for (const f of use) {
      i += 1;
      if (use.length > 1) toast("正在载入 " + i + "/" + use.length + " · " + f.name);
      try {
        const info = await uploadOne(f);
        if (info) added.push(info);
      } catch (e) {
        toast(f.name + " 添加失败：" + e.message, true);
      }
    }
    if (added.length) {
      addFiles(added, false, true);
      toast("已加入 " + added.length + " 个文件");
    } else if (!arcs.length) {
      toast(skip ? "这些文件类型不支持打印" : "没有可加入的文件", true);
    }
    if (arcs.length) {
      toast("压缩包请用「浏览文件 / 文件夹」打开后点「解压预览」再挑文件", true);
    }
  }

  function initDropZone() {
    const panel = document.querySelector(".files-panel");
    if (!panel) return;
    let depth = 0;

    const clear = () => { depth = 0; panel.classList.remove("dragging"); };

    panel.addEventListener("dragenter", (ev) => {
      if (!hasFiles(ev)) return;
      ev.preventDefault();
      depth += 1;
      panel.classList.add("dragging");
    });
    panel.addEventListener("dragover", (ev) => {
      if (!hasFiles(ev)) return;
      ev.preventDefault();
      ev.dataTransfer.dropEffect = "copy";
    });
    panel.addEventListener("dragleave", (ev) => {
      if (!hasFiles(ev)) return;
      depth = Math.max(0, depth - 1);
      if (!depth) panel.classList.remove("dragging");
    });
    panel.addEventListener("drop", (ev) => {
      if (!hasFiles(ev)) return;
      ev.preventDefault();
      ev.stopPropagation();
      clear();
      handleDroppedFiles(ev.dataTransfer.files);
    });

    // 拖到面板外时别让浏览器把当前页面替换成那个文件；松手同样加入列表
    ["dragover"].forEach((t) => {
      window.addEventListener(t, (ev) => { if (hasFiles(ev)) ev.preventDefault(); });
    });
    window.addEventListener("drop", (ev) => {
      if (!hasFiles(ev)) return;
      ev.preventDefault();
      clear();
      handleDroppedFiles(ev.dataTransfer.files);
    });
  }

  /* ---------------- 空状态：双击打开目录浏览 ---------------- */
  function initEmptyHint() {
    const box = $("fileList");
    if (!box) return;
    let hinted = false;
    box.addEventListener("dblclick", (ev) => {
      if (S.files.length || !ev.target.closest("#emptyHint")) return;
      openBrowser(S.lastDir || "");
    });
    box.addEventListener("click", (ev) => {
      if (hinted || S.files.length || !ev.target.closest("#emptyHint")) return;
      hinted = true;
      toast("双击这里可以打开目录浏览");
    });
  }

  /* ---------------- 内建文件浏览器 ---------------- */
  const BR = {
    path: "", parent: "", dirs: [], files: [], sel: new Set(), selDirs: new Set(),
    sort: { key: "name", dir: 1 }, data: null, onPickDir: null,
  };

  function openBrowser(startPath, onPickDir) {
    BR.sel.clear();
    BR.selDirs.clear();
    BR.onPickDir = onPickDir || null;
    $("brSelInfo").textContent = onPickDir ? "（选择目录）" : "";
    $("brAddFolder").textContent = onPickDir ? "用当前目录" : "加入整个文件夹";
    $("brAddSelected").hidden = !!onPickDir;
    $("browserDlg").showModal();
    loadBrowse(startPath || S.lastDir || S.defaultDir || "");
  }

  function closeBrowser() {
    BR.sel.clear();
    BR.selDirs.clear();
    BR.onPickDir = null;
    $("browserDlg").close();
  }

  async function loadBrowse(path) {
    $("brBody").innerHTML = '<div class="br-empty"><span class="spinner"></span></div>';
    try {
      const d = await post("/api/browse", { path: path || "" });
      BR.path = d.path || "";
      BR.parent = d.parent || "";
      BR.dirs = d.dirs || [];
      BR.files = d.files || [];
      BR.data = d;
      $("brPath").value = BR.path;
      if (BR.path) S.lastDir = BR.path;
      renderBrowse(d);
    } catch (e) {
      $("brBody").innerHTML = '<div class="br-empty">' + esc(e.message) +
        '<div class="hint" style="margin-top:8px">可以试试看换个路径，或直接在下方粘贴完整路径</div></div>';
    }
    updateBrFooter();
  }

  function sortedBrowseFiles() {
    const arr = BR.files.slice();
    const key = BR.sort.key;
    const dir = BR.sort.dir;
    if (!key || key === "none") return arr;
    arr.sort((a, b) => {
      let r = 0;
      if (key === "name") r = cmpText(a.name, b.name);
      else if (key === "size") r = (a.size || 0) - (b.size || 0);
      else if (key === "mtime") r = (a.mtime || 0) - (b.mtime || 0);
      else if (key === "kind") r = cmpText(a.kind, b.kind) || cmpText(a.name, b.name);
      if (!r) r = cmpText(a.name, b.name);
      return r * dir;
    });
    return arr;
  }

  function renderBrowse(d) {
    BR.data = d || BR.data || {};
    d = BR.data;
    const rows = [];
    if (d.root) {
      BR.dirs.forEach((x) => {
        rows.push('<div class="br-item dir" data-dir="' + esc(x.path) + '">' +
          '<span class="ic">💽</span><span class="nm">' + esc(x.name) + '</span>' +
          '<span class="go">›</span></div>');
      });
      rows.push('<div class="br-empty" style="padding:26px 20px">选择一个磁盘开始浏览，也可以直接在上方输入目录路径回车。</div>');
    } else {
      if (BR.parent) {
        rows.push('<div class="br-item dir" data-dir="' + esc(BR.parent) + '">' +
          '<span class="ic">↩</span><span class="nm">上一级</span></div>');
      }
      BR.dirs.slice().sort((a, b) => cmpText(a.name, b.name)).forEach((x) => {
        const on = BR.selDirs.has(x.path);
        rows.push('<div class="br-item dir' + (on ? " on" : "") + '" data-dir="' + esc(x.path) + '" data-folder="' + esc(x.path) + '">' +
          '<span class="ic"><input type="checkbox" data-role="dirchk" ' + (on ? "checked" : "") + ' tabindex="-1"></span>' +
          '<span class="ic" style="width:auto">📁</span>' +
          '<span class="nm">' + esc(x.name) + '</span>' +
          '<span class="go">›</span></div>');
      });
      sortedBrowseFiles().forEach((x) => {
        const on = BR.sel.has(x.path);
        const isArc = x.kind === "archive";
        rows.push('<div class="br-item file' + (on ? " on" : "") + '" data-file="' + esc(x.path) + '">' +
          '<span class="ic"><input type="checkbox" ' + (on ? "checked" : "") + ' tabindex="-1"></span>' +
          '<span class="kind-tag kind-' + esc(x.kind) + '">' + kindLabel(x.kind) + '</span>' +
          '<span class="nm">' + esc(x.name) + printedTag(x, true) + '</span>' +
          (isArc ? '<button class="ghost tiny" data-role="unzip">解压预览</button>' : '') +
          '<span class="sz">' + esc(x.sizeText) + '</span></div>');
      });
      if (!BR.dirs.length && !BR.files.length) {
        rows.push('<div class="br-empty">这个位置没有子文件夹，也没有可打印的文件。</div>');
      } else if (!BR.files.length) {
        rows.push('<div class="br-empty" style="padding:18px">当前文件夹没有可打印文件（只有子文件夹）。勾选文件夹可以整包加入。</div>');
      }
    }
    $("brBody").innerHTML = rows.join("");

    $("brBody").querySelectorAll("[data-dir]").forEach((el) => {
      const folder = el.dataset.folder;
      const chk = el.querySelector('input[data-role="dirchk"]');
      if (chk) {
        chk.addEventListener("click", (ev) => {
          ev.stopPropagation();
          if (BR.selDirs.has(folder)) BR.selDirs.delete(folder); else BR.selDirs.add(folder);
          chk.checked = BR.selDirs.has(folder);
          el.classList.toggle("on", chk.checked);
          updateBrFooter();
        });
      }
      el.addEventListener("click", () => loadBrowse(el.dataset.dir));
    });

    $("brBody").querySelectorAll("[data-file]").forEach((el) => {
      const path = el.dataset.file;
      const info = BR.files.find((f) => f.path === path) || {};
      const uz = el.querySelector('button[data-role="unzip"]');
      if (uz) {
        uz.addEventListener("click", (ev) => {
          ev.stopPropagation();
          openArchive(path);
        });
      }
      el.addEventListener("dblclick", () => {
        if (info.kind === "archive") openArchive(path);
      });
      el.addEventListener("click", (ev) => {
        if (ev.target.closest("button")) return;
        if (BR.sel.has(path)) BR.sel.delete(path); else BR.sel.add(path);
        el.classList.toggle("on", BR.sel.has(path));
        const cb = el.querySelector('input[type="checkbox"]');
        if (cb) cb.checked = BR.sel.has(path);
        updateBrFooter();
      });
    });
  }

  function updateBrFooter() {
    const n = BR.sel.size;
    const m = BR.selDirs.size;
    $("brAddSelected").textContent = "加入选中 (" + (n + m) + ")";
    const parts = [];
    if (BR.path) parts.push("当前：" + BR.path);
    parts.push(BR.files.length + " 个文件");
    if (BR.dirs.length) parts.push(BR.dirs.length + " 个子文件夹");
    if (n || m) parts.push("已选 " + [n ? n + " 个文件" : "", m ? m + " 个文件夹" : ""].filter(Boolean).join(" + "));
    $("brCount").textContent = parts.join(" · ");
    $("brAddFolder").disabled = !BR.path;
  }

  async function brAddSelected() {
    const files = Array.from(BR.sel);
    const dirs = Array.from(BR.selDirs);
    if (!files.length && !dirs.length) { toast("还没有勾选文件或文件夹", true); return; }
    const archiveFiles = files.filter((p) => {
      const f = BR.files.find((x) => x.path === p);
      return f && f.kind === "archive";
    });
    // 只勾了一个压缩包：进解压预览，让你挑里面的文件
    if (archiveFiles.length === 1 && files.length === 1 && !dirs.length) {
      openArchive(archiveFiles[0]);
      return;
    }
    try {
      const d = await post("/api/files", {
        paths: files.concat(dirs), deep: true, recursive: $("chkRecursive").checked,
      });
      const errs = (d.archiveErrors || []).map((e) => e.error);
      if (errs.length) toast(errs[0], true);
      addFiles(d.files, false);
      closeBrowser();
      toast("已加入 " + (d.files || []).length + " 个文件" + (archiveFiles.length ? "（含压缩包内容）" : ""));
    } catch (e) { toast(e.message, true); }
  }

  async function brAddFolder() {
    if (!BR.path) { toast("请先进入一个文件夹", true); return; }
    if (BR.onPickDir) {
      const fn = BR.onPickDir;
      BR.onPickDir = null;
      closeBrowser();
      fn(BR.path);
      return;
    }
    try {
      const d = await post("/api/scan", { folder: BR.path, recursive: $("chkRecursive").checked });
      addFiles(d.files, false);
      $("scanInfo").textContent = "来源：" + BR.path;
      closeBrowser();
      toast("已加入 " + (d.files || []).length + " 个文件");
    } catch (e) { toast(e.message, true); }
  }

  /* ---------------- 解压预览 ---------------- */
  const ARC = { path: "", name: "", entries: [], sel: new Set(), keyword: "" };

  async function openArchive(path) {
    ARC.path = path;
    ARC.name = String(path).split(/[\\/]/).pop();
    ARC.entries = [];
    ARC.sel = new Set();
    ARC.keyword = "";
    $("arcTitle").textContent = ARC.name;
    $("arcSearch").value = "";
    $("arcAll").checked = false;
    $("arcInfo").textContent = "";
    $("arcCount").textContent = "";
    $("arcBody").innerHTML = '<div class="br-empty"><span class="spinner"></span> 正在读取压缩包内容…</div>';
    if (!$("archiveDlg").open) $("archiveDlg").showModal();
    try {
      const d = await post("/api/archive/list", { path });
      ARC.entries = d.entries || [];
      // 默认勾选所有可打印文件（发票包通常就是全打）
      ARC.entries.forEach((e) => { if (e.printable) ARC.sel.add(e.name); });
      const printable = ARC.entries.filter((e) => e.printable).length;
      $("arcInfo").textContent = d.kind.toUpperCase() + " · 共 " + ARC.entries.length +
        " 项，其中 " + printable + " 个可打印";
      if (d.encrypted) toast("这个压缩包有密码，可能解不开", true);
      if (!printable) toast("包里没有可打印的文件", true);
      renderArc();
    } catch (e) {
      $("arcBody").innerHTML = '<div class="br-empty">' + esc(e.message) + "</div>";
    }
  }

  function renderArc() {
    const kw = (ARC.keyword || "").trim().toLowerCase();
    const items = ARC.entries.filter((e) => !kw || e.name.toLowerCase().indexOf(kw) >= 0);
    if (!items.length) {
      $("arcBody").innerHTML = '<div class="br-empty">' + (ARC.entries.length ? "没有匹配的文件" : "压缩包是空的") + "</div>";
      updateArcFooter();
      return;
    }
    $("arcBody").innerHTML = items.map((e) => {
      const on = ARC.sel.has(e.name);
      const slash = e.name.lastIndexOf("/");
      const dir = slash > 0 ? e.name.slice(0, slash + 1) : "";
      const base = slash > 0 ? e.name.slice(slash + 1) : e.name;
      return '<div class="arc-item' + (on ? " on" : "") + (e.printable ? "" : " dis") + '" data-name="' + esc(e.name) + '">' +
        '<input type="checkbox" ' + (on ? "checked" : "") + ' ' + (e.printable ? "" : "disabled") + ' tabindex="-1">' +
        '<span class="kind-tag kind-' + esc(e.kind) + '">' + kindLabel(e.kind) + "</span>" +
        '<span class="nm">' + (dir ? '<span class="arc-path">' + esc(dir) + "</span>" : "") + esc(base) + "</span>" +
        '<span class="sz">' + esc(e.sizeText) + "</span></div>";
    }).join("");
    $("arcBody").querySelectorAll("[data-name]").forEach((el) => {
      const name = el.dataset.name;
      const entry = ARC.entries.find((x) => x.name === name) || {};
      if (!entry.printable) return;
      el.addEventListener("click", () => {
        if (ARC.sel.has(name)) ARC.sel.delete(name); else ARC.sel.add(name);
        el.classList.toggle("on", ARC.sel.has(name));
        const cb = el.querySelector('input[type="checkbox"]');
        if (cb) cb.checked = ARC.sel.has(name);
        updateArcFooter();
      });
    });
    updateArcFooter();
  }

  function updateArcFooter() {
    const n = ARC.sel.size;
    $("arcExtract").textContent = "解压并加入 (" + n + ")";
    $("arcExtract").disabled = !n;
    const printable = ARC.entries.filter((e) => e.printable);
    $("arcAll").checked = printable.length > 0 && printable.every((e) => ARC.sel.has(e.name));
    $("arcCount").textContent = n
      ? "已选 " + n + " 个文件" + (printable.length ? "（包内可打印 " + printable.length + " 个）" : "")
      : "勾选要打印的文件后点右侧按钮";
  }

  async function doExtract() {
    const names = Array.from(ARC.sel);
    if (!names.length) { toast("先勾选要解压的文件", true); return; }
    $("arcExtract").disabled = true;
    $("arcExtract").textContent = "正在解压…";
    try {
      const d = await post("/api/archive/extract", { path: ARC.path, names });
      addFiles(d.files, false);
      $("archiveDlg").close();
      if ($("browserDlg").open) closeBrowser();
      let msg = "已加入 " + (d.files || []).length + " 个文件";
      if (d.skipped) msg += "，跳过 " + d.skipped + " 个不支持的类型";
      toast(msg);
    } catch (e) {
      toast(e.message, true);
    } finally {
      updateArcFooter();
    }
  }

  /* ---------------- 手动粘贴路径 ---------------- */
  async function manualAdd() {
    const text = $("manualPaths").value || "";
    const paths = text.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
    if (!paths.length) { toast("先粘贴至少一个路径", true); return; }
    try {
      const d = await post("/api/files", {
        paths, recursive: $("manualRecursive").checked, deep: true,
      });
      if ((d.files || []).length) {
        addFiles(d.files, false);
        $("manualZone").hidden = true;
        $("manualPaths").value = "";
        toast("已加入 " + d.files.length + " 个文件");
      }
      if ((d.missing || []).length) {
        toast("有 " + d.missing.length + " 个路径不存在", true);
      }
    } catch (e) { toast(e.message, true); }
  }

  async function rescan() {
    const info = $("scanInfo").textContent;
    const m = info.match(/^来源：(.*)$/);
    if (!m) { toast("还没有文件夹来源，请先选择文件夹", true); return; }
    try {
      const d = await post("/api/scan", { folder: m[1], recursive: $("chkRecursive").checked });
      addFiles(d.files, true);
      toast("已重新扫描：" + (d.files || []).length + " 个文件");
    } catch (e) { toast(e.message, true); }
  }

  function selectedFiles() { return S.files.filter((f) => f.checked); }

  /* ---------------- 预设 ---------------- */
  function presetName(p) {
    if (p && p.name) return p.name;
    return labelOf(p);
  }

  function labelOf(p) {
    if (!p) return "未选择预设";
    const parts = [
      p.paper,
      ORIENT_TEXT[p.orientation] || "纵向",
      { simplex: "单面", long: "双面·长边", short: "双面·短边" }[p.duplex] || "单面",
      p.color === "color" ? "彩色" : "黑白",
      (p.copies || 1) + "份",
    ];
    if (p.pageRange === "odd") parts.push("仅奇数页");
    if (p.pageRange === "even") parts.push("仅偶数页");
    return parts.join(" · ");
  }

  function activePreset() {
    return S.presets.find((p) => p.id === S.activeId) || null;
  }

  /* 收藏（星标＝默认预设）置顶，其余保持原有顺序 */
  function orderedPresets() {
    const star = S.presets.filter((p) => p.id === S.defaultId);
    const rest = S.presets.filter((p) => p.id !== S.defaultId);
    return star.concat(rest);
  }

  function renderPresets() {
    const box = $("presetList");
    if (!S.presets.length) {
      box.innerHTML = '<div class="empty" style="min-height:120px"><div>还没有预设</div>' +
        '<div class="hint">点右上角「新建」或下方按钮创建一套</div></div>';
    } else {
      box.innerHTML = orderedPresets().map((p) => {
        const badges = [
          '<span class="hi">' + esc(p.paper) + '</span>',
          '<span>' + (ORIENT_TEXT[p.orientation] || "纵向") + '</span>',
          '<span>' + ({ simplex: "单面", long: "双面·长边", short: "双面·短边" }[p.duplex] || "单面") + '</span>',
          '<span class="' + (p.color === "color" ? "hi" : "mono") + '">' + (p.color === "color" ? "彩色" : "黑白") + '</span>',
          '<span>' + (p.copies || 1) + ' 份</span>',
        ];
        if (p.pageRange && p.pageRange !== "all") {
          badges.push('<span>' + (p.pageRange === "odd" ? "仅奇数页" : "仅偶数页") + '</span>');
        }
        return '<div class="preset-card' + (p.id === S.activeId ? " selected" : "") + '" data-id="' + esc(p.id) + '">' +
          '<div class="pc-head">' +
          '<span class="pc-name" title="' + esc(presetName(p)) + '">' + esc(presetName(p)) + '</span>' +
          '<span class="pc-star' + (p.id === S.defaultId ? " on" : "") + '" data-star="1" title="' +
          (p.id === S.defaultId ? "已收藏：点击取消收藏（仍可手动选中）" : "收藏这套预设（置顶并作为默认选中）") + '">★</span>' +
          '<span class="pc-slot">' +
          '<button type="button" class="pc-btn" data-act="edit" title="编辑这套预设">编辑</button>' +
          '<button type="button" class="pc-btn del" data-act="del" title="删除这套预设">删除</button>' +
          '</span>' +
          '</div>' +
          '<div class="pc-printer" title="' + esc(p.printer) + '">' + (esc(p.printer) || "（未指定打印机）") + '</div>' +
          '<div class="pc-badges">' + badges.join("") + '</div>' +
          '</div>';
      }).join("");
    }
    box.insertAdjacentHTML("beforeend",
      '<button class="add-card" id="btnNewPreset2">＋ 新建一套打印预设</button>');

    box.querySelectorAll(".preset-card").forEach((card) => {
      const id = card.dataset.id;
      card.addEventListener("click", (ev) => {
        const star = ev.target.closest("[data-star]");
        if (star) { ev.stopPropagation(); setDefaultPreset(id); return; }
        const act = ev.target.closest("[data-act]");
        if (act) {
          ev.stopPropagation();
          if (act.dataset.act === "edit") openPresetDialog(id);
          if (act.dataset.act === "del") deletePreset(id);
          return;
        }
        S.activeId = id;
        renderPresets();
        renderSummary();
        saveSessionSoon();
      });
    });
    const add2 = $("btnNewPreset2");
    if (add2) add2.addEventListener("click", () => openPresetDialog(null));
  }

  async function setDefaultPreset(id) {
    try {
      const d = await post("/api/presets/default", { id });
      S.presets = d.state.presets;
      S.defaultId = d.state.defaultId;
      renderPresets();
      toast("已将「" + presetName(S.presets.find((p) => p.id === id)) + "」设为默认预设");
    } catch (e) { toast(e.message, true); }
  }

  async function deletePreset(id) {
    const p = S.presets.find((x) => x.id === id);
    if (!confirm("确定删除预设「" + presetName(p) + "」？")) return;
    try {
      const d = await post("/api/presets/delete", { id });
      S.presets = d.state.presets;
      S.defaultId = d.state.defaultId;
      if (S.activeId === id) S.activeId = S.defaultId || (S.presets[0] && S.presets[0].id) || "";
      renderPresets();
      renderSummary();
      toast("预设已删除");
    } catch (e) { toast(e.message, true); }
  }

  /* ---------------- 预设编辑对话框 ---------------- */
  function segSet(id, value) {
    const box = $(id);
    Array.from(box.querySelectorAll("button")).forEach((b) => {
      b.classList.toggle("on", b.dataset.v === value);
    });
  }
  function segOn(id) {
    const b = $(id).querySelector("button.on");
    return b ? b.dataset.v : "";
  }

  function fillPrinterOptions(selected) {
    const sel = $("fPrinter");
    sel.innerHTML = S.printers.map((p) =>
      '<option value="' + esc(p.name) + '"' + (p.name === selected ? " selected" : "") + '>' +
      esc(p.name) + (p.isDefault ? "（系统默认）" : "") + '</option>').join("");
    if (!S.printers.length) sel.innerHTML = '<option value="">没有可用打印机</option>';
  }

  function fillPaperOptions(selected, printer, targetId, hintId) {
    const box = $(targetId || "fPaper");
    const items = S.paperCache[printer] || [];
    let vis = items.filter((p) => p.visible);
    if (selected && !vis.some((p) => p.name === selected)) {
      const extra = items.find((p) => p.name === selected) || { name: selected, id: 0, w: 0, h: 0 };
      vis = [extra].concat(vis);
    }
    if (!vis.length) {
      vis = [{ name: selected || "A4", id: 0, w: 0, h: 0 }];
    }
    box.innerHTML = vis.map((p) =>
      '<option value="' + esc(p.name) + '" data-id="' + (p.id || 0) + '"' +
      (p.name === selected ? " selected" : "") + ">" + esc(p.name) +
      (p.w ? "　" + p.w + "×" + p.h + "mm" : "") + "</option>").join("");
    const hint = $(hintId || "paperHint");
    if (!hint) return;
    if (items.length) {
      hint.textContent = "驱动共 " + items.length + " 种，当前显示 " + vis.length + " 种";
    } else {
      hint.textContent = "";
    }
  }

  async function loadPapers(printer, force) {
    if (!printer) return [];
    if (!force && S.paperCache[printer]) return S.paperCache[printer];
    const d = await post("/api/papers", { printer });
    S.paperCache[printer] = d.papers || [];
    return S.paperCache[printer];
  }

  /* ---------------- 管理纸张 ---------------- */
  const PAPER = { printer: "", items: [], sel: new Set(), keyword: "" };

  async function openPaperManager() {
    const printer = $("fPrinter").value;
    if (!printer) { toast("先选一台打印机", true); return; }
    PAPER.printer = printer;
    PAPER.keyword = "";
    $("paperSearch").value = "";
    $("paperDlgSub").textContent = printer;
    $("paperList").innerHTML = '<div class="br-empty"><span class="spinner"></span></div>';
    $("paperDlg").showModal();
    try {
      PAPER.items = await loadPapers(printer, true);
    } catch (e) {
      $("paperList").innerHTML = '<div class="br-empty">' + esc(e.message) + "</div>";
      return;
    }
    PAPER.sel = new Set(PAPER.items.filter((p) => p.visible).map((p) => p.name));
    renderPaperList();
  }

  function renderPaperList() {
    const kw = (PAPER.keyword || "").trim().toLowerCase();
    const items = PAPER.items.filter((p) => !kw || p.name.toLowerCase().indexOf(kw) >= 0);
    if (!items.length) {
      $("paperList").innerHTML = '<div class="br-empty">没有匹配的纸张</div>';
      return;
    }
    $("paperList").innerHTML = items.map((p) => {
      const on = PAPER.sel.has(p.name);
      return '<div class="paper-row' + (on ? " on" : "") + '" data-name="' + esc(p.name) + '">' +
        '<input type="checkbox" ' + (on ? "checked" : "") + ' tabindex="-1">' +
        '<span class="nm">' + esc(p.name) + "</span>" +
        (p.used ? '<span class="pin">已用于预设</span>' : "") +
        '<span class="dim2">' + (p.w ? p.w + "×" + p.h + " mm" : "") + "</span></div>";
    }).join("");
    $("paperList").querySelectorAll("[data-name]").forEach((el) => {
      const name = el.dataset.name;
      el.addEventListener("click", () => {
        if (PAPER.sel.has(name)) PAPER.sel.delete(name); else PAPER.sel.add(name);
        el.classList.toggle("on", PAPER.sel.has(name));
        const cb = el.querySelector('input[type="checkbox"]');
        if (cb) cb.checked = PAPER.sel.has(name);
      });
    });
  }

  async function savePapers() {
    const set = {};
    PAPER.items.forEach((p) => { set[p.name] = PAPER.sel.has(p.name); });
    try {
      await post("/api/papers/prefs", { set });
      S.paperCache[PAPER.printer] = null;
      const items = await loadPapers(PAPER.printer, true);
      const cur = $("fPaper").value;
      fillPaperOptions(items.some((p) => p.visible && p.name === cur) ? cur : "A4", PAPER.printer);
      $("paperDlg").close();
      toast("已保存纸张列表");
    } catch (e) { toast(e.message, true); }
  }

  async function refreshCapsHint() {
    const name = $("fPrinter").value;
    const hint = $("printerCapsHint");
    if (!name) { hint.textContent = ""; return; }
    let caps = S.capsCache[name];
    if (!caps) {
      hint.textContent = "正在读取打印机能力…";
      try {
        const d = await get("/api/caps?printer=" + encodeURIComponent(name));
        caps = d.caps || {};
        S.capsCache[name] = caps;
      } catch (e) { hint.textContent = ""; return; }
    }
    const msgs = [];
    const pInfo = S.printers.find((p) => p.name === name) || {};
    msgs.push("驱动：" + (pInfo.driver || "-"));
    if (caps.defaultColor === 2) msgs.push("默认彩色输出");
    else if (caps.defaultColor === 1) msgs.push("默认黑白输出");
    if (caps.duplex && caps.duplex > 1) msgs.push("支持自动双面");
    else msgs.push("双面：驱动未声明，选双面后若不生效会按单面输出");
    hint.textContent = msgs.filter(Boolean).join(" · ");
    hint.className = "hint";
  }

  async function openPresetDialog(id) {
    const base = id ? S.presets.find((p) => p.id === id) : null;
    const fallbackPrinter = (activePreset() && activePreset().printer) || S.systemDefault || (S.printers[0] && S.printers[0].name) || "";
    S.draft = base ? JSON.parse(JSON.stringify(base)) : {
      id: "", name: "", printer: fallbackPrinter, paper: "A4", orientation: "portrait",
      duplex: "simplex", color: "mono", copies: 1, quality: "high", fit: "fit",
      pageRange: "all", note: "",
    };
    $("presetDlgTitle").textContent = base ? "编辑预设" : "新建预设";
    $("fName").value = S.draft.name || "";
    fillPrinterOptions(S.draft.printer);
    $("fPaper").innerHTML = '<option value="">正在读取纸张…</option>';
    segSet("fOrientation", S.draft.orientation);
    segSet("fDuplex", S.draft.duplex);
    segSet("fColor", S.draft.color);
    $("fCopies").value = S.draft.copies || 1;
    $("fQuality").value = S.draft.quality || "high";
    $("fFit").value = S.draft.fit || "fit";
    $("fPageRange").value = S.draft.pageRange || "all";
    $("fPageRangeText").value = S.draft.pageRangeText || "";
    syncPageRangeBox("fPageRange", "fPageRangeBox");
    $("fNote").value = S.draft.note || "";
    $("btnDelPreset").style.display = base ? "" : "none";
    refreshCapsHint();
    $("presetDlg").showModal();
    setTimeout(() => $("fName").focus(), 30);
    try {
      await loadPapers(S.draft.printer);
    } catch (e) { /* 纸张读取失败不影响其它字段编辑 */ }
    fillPaperOptions(S.draft.paper || "A4", S.draft.printer);
  }

  function syncPageRangeBox(selId, boxId) {
    const v = $(selId).value;
    const box = $(boxId);
    if (box) box.hidden = v !== "custom";
  }

  /* 与后端同一套解析规则的前端校验：能解析出至少 1 页 */
  function parsePageText(text) {
    let s = String(text || "").toLowerCase();
    s = s.replace(/，/g, ",").replace(/[－—–]/g, "-").replace(/[\s]/g, "").replace(/页/g, "");
    if (!s) return null;
    const out = new Set();
    s.split(",").forEach((part) => {
      if (!part) return;
      const m = part.match(/^(\d+)(?:-(\d+))?$/);
      if (!m) return;
      const a = parseInt(m[1], 10);
      const b = m[2] ? parseInt(m[2], 10) : a;
      if (!a) return;
      const lo = Math.min(a, b);
      const hi = Math.min(Math.max(a, b), lo + 5000);
      for (let i = lo; i <= hi; i += 1) out.add(i);
    });
    return out.size ? out : null;
  }

  async function savePreset() {
    const name = $("fName").value.trim();
    if (!name) { toast("给预设起个名字吧", true); $("fName").focus(); return; }
    const draftId = S.draft.id || "";
    if (S.presets.some((p) => p.id !== draftId &&
        String(p.name || "").trim().toLowerCase() === name.toLowerCase())) {
      toast("已有同名预设「" + name + "」，换个名字吧", true);
      $("fName").focus();
      return;
    }
    const paperSel = $("fPaper");
    const opt = paperSel.selectedOptions && paperSel.selectedOptions[0];
    const pageRange = $("fPageRange").value;
    const pageRangeText = $("fPageRangeText").value.trim();
    if (pageRange === "custom" && !parsePageText(pageRangeText)) {
      toast("自定义页码看不懂，写成 1-3 或 1-3,5,8-10 这样", true);
      $("fPageRangeText").focus();
      return;
    }
    const preset = {
      id: S.draft.id || "",
      name,
      printer: $("fPrinter").value,
      paper: paperSel.value || "A4",
      paperId: parseInt((opt && opt.dataset && opt.dataset.id) || "0", 10) || 0,
      orientation: segOn("fOrientation"),
      duplex: segOn("fDuplex"),
      color: segOn("fColor"),
      copies: Math.max(1, Math.min(999, parseInt($("fCopies").value, 10) || 1)),
      quality: $("fQuality").value,
      fit: $("fFit").value,
      pageRange,
      pageRangeText: pageRange === "custom" ? pageRangeText : "",
      note: $("fNote").value.trim(),
    };
    try {
      const d = await post("/api/presets", { preset });
      S.presets = d.state.presets;
      S.defaultId = d.state.defaultId;
      S.activeId = d.preset.id;
      $("presetDlg").close();
      renderPresets();
      renderSummary();
      toast("预设已保存");
    } catch (e) { toast(e.message, true); }
  }

  /* ---------------- 摘要 ---------------- */
  function renderSummary() {
    const sel = selectedFiles();
    const known = sel.filter((f) => f.pages != null);
    const knownPages = known.reduce((a, f) => a + (f.pages || 0), 0);
    const p = activePreset();
    let line1, line2;
    if (!S.files.length) {
      line1 = "<b>尚未选择文件</b>";
      line2 = "先挑文件，再挑预设";
    } else {
      line1 = "<b>" + sel.length + "</b> 个文件待打印" +
        (known.length ? " · 已知 <b>" + knownPages + "</b> 页" : "") +
        (sel.length !== known.length ? ' <span class="muted">（' + (sel.length - known.length) + " 个待转换）</span>" : "");
      line2 = p ? ("预设：" + esc(presetName(p)) + " · " + esc(p.printer || "未指定打印机")) : "还没有可用预设";
      const tuned = sel.filter((f) => f.override);
      if (tuned.length) {
        line2 += ' · <b style="color:#1d4ed8">' + tuned.length + "</b> 个文件有单独调整";
      }
      const own = sel.filter((f) => f.presetId && (!p || f.presetId !== p.id));
      if (own.length) {
        line2 = "默认预设：" + esc(p ? presetName(p) : "无") + " · <b>" + own.length +
          "</b> 个文件用了独立预设" + (tuned.length ? " · <b>" + tuned.length + "</b> 个有单独调整" : "");
      }
    }
    $("summary").innerHTML = line1 + '<div class="muted">' + line2 + "</div>";
  }

  /* ---------------- 打印 ---------------- */
  let pendingPrint = null;

  function askPrint() {
    const sel = selectedFiles();
    if (!sel.length) { toast("先勾选要打印的文件", true); return; }
    const preset = activePreset();
    if (!preset) { toast("先选一个打印预设", true); return; }
    if (!preset.printer) { toast("该预设没有指定打印机", true); return; }
    if (STORE_LOCKED()) { toast("已有任务在进行中", true); return; }

    const dry = $("chkDryRun").checked;
    // 单个文件指定过别的预设就单独下发
    const assignments = {};
    sel.forEach((f) => {
      if (f.presetId && f.presetId !== preset.id) assignments[f.path] = f.presetId;
    });
    // 单独调整过的文件：把合并后的参数直接带过去
    const overrides = {};
    sel.forEach((f) => {
      if (f.override) overrides[f.path] = Object.assign({}, f.override, { printer: preset.printer });
    });
    pendingPrint = { files: sel.map((f) => f.path), presetId: preset.id, dryRun: dry, assignments, overrides };
    const pages = sel.filter((f) => f.pages != null).reduce((a, f) => a + f.pages, 0);
    const rows = [
      ["目标打印机", esc(preset.printer)],
      ["打印预设", esc(presetName(preset))],
      ["纸张/方向", esc(preset.paper) + " · " + (ORIENT_TEXT[preset.orientation] || "纵向")],
      ["双面/颜色", (DUPLEX_TEXT[preset.duplex] || "单面") + " · " + (preset.color === "color" ? "彩色" : "黑白")],
      ["份数", (preset.copies || 1) + " 份"],
      ["文件数", sel.length + " 个" + (pages ? "（已知 " + pages + " 页）" : "")],
    ];
    const overridesList = sel.filter((f) => overrides[f.path]);
    if (overridesList.length) {
      rows.push(["单文件调整", overridesList.length + " 个文件：" + overridesList.map((f) => {
        const sum = overrideSummary(f);
        return esc(f.displayName || f.name) + (sum.length ? "（" + esc(sum.join(" / ")) + "）" : "");
      }).join("；")]);
    }
    const overrides2 = sel.filter((f) => assignments[f.path]);
    if (overrides2.length) {
      rows.push(["独立预设", overrides2.length + " 个文件：" + overrides2.map((f) =>
        esc((S.presets.find((p) => p.id === f.presetId) || {}).name || "?")).join(" / ")]);
    }
    rows.push(["模式", dry ? "<b style='color:#b45309'>演练（不实际出纸）</b>" : "真实打印"]);
    $("confirmList").innerHTML = rows.map((r) =>
      "<li><span>" + r[0] + "</span><span>" + r[1] + "</span></li>").join("");
    $("btnConfirmGo").textContent = dry ? "开始演练" : "确认，开始打印";
    $("confirmDlg").showModal();
  }

  function STORE_LOCKED() {
    return S.job && (S.job.phase === "preparing" || S.job.phase === "printing");
  }

  async function doPrint() {
    if (!pendingPrint) return;
    $("confirmDlg").close();
    try {
      const d = await post("/api/print", pendingPrint);
      S.jobClock = null;
      S.job = d.job;
      syncJobClock(d.job);
      S.logShown = 0;
      openJobPanel();
      startPolling();
    } catch (e) { toast(e.message, true); }
  }

  function openJobPanel() {
    $("jobOverlay").classList.add("show");
    $("jobLog").innerHTML = "";
    $("btnReport").style.display = "none";
    $("btnCloseJob").disabled = true;
    $("btnCancelJob").style.display = "";
    $("jobBar").className = "";
    S.logShown = 0;
    renderJob();
    startJobTicker();
  }

  function syncJobClock(j) {
    const now = performance.now();
    const server = Number(j && j.elapsed) || 0;
    const running = j && (j.phase === "preparing" || j.phase === "printing");
    const c = S.jobClock;
    let elapsed = server;
    if (running && c) {
      // 正常打印/转换时服务端可能被 GDI/COM 占住，轮询间隔会拉长到 1~2 秒；
      // 以服务端耗时为锚点本机继续走秒，同时保证本地已经走到的整秒不倒退。
      elapsed = Math.max(server, c.elapsed + (now - c.at) / 1000);
    }
    S.jobClock = { elapsed: elapsed, at: now };
  }

  function jobElapsedNow() {
    const j = S.job;
    if (!j) return 0;
    const running = j.phase === "preparing" || j.phase === "printing";
    const server = Number(j.elapsed) || 0;
    if (!running) return server;
    const c = S.jobClock;
    if (!c) return server;
    return Math.max(server, c.elapsed + (performance.now() - c.at) / 1000);
  }

  /* 进行中按整秒步进显示；结束（完成/取消/出错）后显示精确到 0.1 秒的总耗时 */
  function jobElapsedText(j) {
    const running = j && (j.phase === "preparing" || j.phase === "printing");
    const sec = jobElapsedNow();
    return running ? String(Math.floor(sec)) : sec.toFixed(1);
  }

  function startJobTicker() {
    stopJobTicker();
    const tick = () => {
      S.jobTick = null;
      const el = $("jobElapsed");
      const j = S.job;
      if (!el || !j || (j.phase !== "preparing" && j.phase !== "printing")) return;
      el.textContent = jobElapsedText(j);
      // 对齐到下一个整秒边界再刷新，秒数准点 +1，不做 0.1 秒连续滚动
      const frac = jobElapsedNow() % 1;
      S.jobTick = setTimeout(tick, Math.max(50, (1 - frac) * 1000 + 20));
    };
    S.jobTick = setTimeout(tick, 150);
  }

  function stopJobTicker() {
    if (S.jobTick) { clearTimeout(S.jobTick); S.jobTick = null; }
  }

  function startPolling() {
    stopPolling();
    const gen = S.pollGen;
    // 串行轮询：上一次返回后再排下一次，避免服务端响应慢时多个请求并发、
    // 旧快照后到把耗时/进度覆盖回更早的值
    const tick = async () => {
      if (gen !== S.pollGen) return;
      S.pollTimer = null;
      let d = null;
      try {
        d = await get("/api/job");
      } catch (e) { d = null; }
      if (gen !== S.pollGen) return;
      if (d && d.job) {
        S.job = d.job;
        syncJobClock(d.job);
        renderJob();
        syncPageCounts(d.job.results);
        if (["done", "cancelled", "error"].indexOf(d.job.phase) >= 0) {
          stopJobTicker();
          stopPolling();
          $("btnCloseJob").disabled = false;
          $("btnCancelJob").style.display = "none";
          if (d.job.phase === "done") $("btnReport").style.display = "";
          if (d.job.phase === "done" && !d.job.dryRun) toast("打印完成");
          // 打了新的东西：刷新"已打印"标记，日志页开着就整体刷新
          refreshPrintedMarks();
          if (S.tab === "history") loadHistory();
          return;
        }
      }
      if (gen === S.pollGen) S.pollTimer = setTimeout(tick, 700);
    };
    S.pollTimer = setTimeout(tick, 700);
  }

  function stopPolling() {
    S.pollGen++;
    if (S.pollTimer) { clearTimeout(S.pollTimer); S.pollTimer = null; }
  }

  /* 把任务里算出来的页数回填到文件列表，免得一直显示"待转换" */
  function syncPageCounts(results) {
    let changed = false;
    (results || []).forEach((r) => {
      if (!r.ok || !r.pages) return;
      const f = S.files.find((x) => x.path === r.file);
      if (!f || f.pages === r.pages) return;
      f.pages = r.pages;
      const tr = document.querySelector('#fileList tr[data-i="' + S.files.indexOf(f) + '"]');
      const cell = tr && tr.querySelector("td.col-pages");
      if (cell) cell.textContent = r.pages;
      changed = true;
    });
    if (changed) renderSummary();
  }

  function renderJob() {
    const j = S.job;
    if (!j) return;
    const phaseText = {
      preparing: "正在准备文档",
      printing: j.dryRun ? "正在演练（不发送到打印机）" : "正在打印",
      done: j.dryRun ? "演练完成" : "打印完成",
      cancelled: "已取消",
      error: "出现错误",
    }[j.phase] || j.phase;

    $("jobTitle").innerHTML = (j.phase === "done" ? "✅ " : j.phase === "error" ? "⛔ " :
      j.phase === "cancelled" ? "⏹ " : '<span class="spinner"></span> ') + esc(phaseText);

    $("jobPhase").textContent = j.message || "";
    $("jobBar").style.width = Math.max(2, j.percent || 0) + "%";
    $("jobBar").className = j.phase === "done" ? "ok" : j.phase === "error" ? "err" : "";

    const okFiles = (j.results || []).filter((r) => r.ok).length;
    const badFiles = (j.results || []).filter((r) => !r.ok).length;
    $("jobStats").innerHTML =
      "<span>已完成文件 <b>" + okFiles + "</b></span>" +
      (badFiles ? "<span style='color:#d92d20'>失败 <b>" + badFiles + "</b></span>" : "") +
      "<span>已打印页 <b>" + j.pagesDone + "</b> / " + (j.totalPages || "?") + "</span>" +
      (j.copies > 1 ? "<span>份数 <b>" + j.copies + "</b></span>" : "") +
      "<span>耗时 <b id=\"jobElapsed\">" + jobElapsedText(j) + "</b> 秒</span>";

    const rows = (j.results || []).map((r) => {
      const name = String(r.file).split(/[\\/]/).pop();
      if (r.ok) {
        return '<div class="ok">✓ ' + esc(name) + ' <span class="dim">' + (r.pages || "") + ' 页</span></div>';
      }
      return '<div class="err">✗ ' + esc(name) + ' <span class="dim">' + esc(r.error || "失败") + '</span></div>';
    });
    if (j.phase === "printing" || j.phase === "preparing") {
      rows.push('<div class="dim">… ' + esc(String(j.currentFile || "").split(/[\\/]/).pop()) +
        " " + esc(j.currentPage || "") + "</div>");
    }
    $("jobLog").innerHTML = rows.join("");
    $("jobLog").scrollTop = $("jobLog").scrollHeight;
  }

  /* ---------------- 预览 ---------------- */
  async function openPreview() {
    const sel = selectedFiles();
    const target = sel[0] || S.files[0];
    if (!target) { toast("先选择文件", true); return; }
    const preset = activePreset();
    if (!preset) { toast("先选一个打印预设", true); return; }
    S.previewFiles = sel.length ? sel : [target];
    S.previewIdx = 0;
    S.previewPages = target.pages || 1;
    S.previewPage = 1;
    $("previewTitle").textContent = target.name;
    $("previewSide").innerHTML = "";
    $("previewDlg").showModal();
    await loadPreview(target, effectivePreset(target));
  }

  async function loadPreview(file, preset) {
    const canvas = $("previewCanvas");
    canvas.innerHTML = '<div class="empty" style="padding:16px"><span class="spinner"></span>' +
      '<div style="margin-top:10px;font-size:12px;line-height:1.5">正在按打印机纸张计算版面…<br>' +
      '<span style="font-size:11px">首次预览需要连接打印机，可能要几秒</span></div></div>';
    try {
      const r = await fetch("/api/preview", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        // 传合并后的预设对象，这样单文件调整（含自动方向）在预览里也生效
        body: JSON.stringify({ path: file.path, preset: preset, page: S.previewPage }),
      });
      if (!r.ok) {
        let msg = "预览失败";
        try { const j = await r.json(); msg = j.error || msg; } catch (e) {}
        throw new Error(msg);
      }
      const total = parseInt(r.headers.get("X-Total-Pages") || "0", 10);
      if (total > 0) {
        S.previewPages = total;
        if (file.pages !== total) {
          file.pages = total;
          const i = S.files.indexOf(file);
          const tr = document.querySelector('#fileList tr[data-i="' + i + '"]');
          const cell = tr && tr.querySelector("td.col-pages");
          if (cell) cell.textContent = total;
        }
      }
      const blob = await r.blob();
      const url = URL.createObjectURL(blob);
      canvas.innerHTML = '<img src="' + url + '" alt="预览">';
      const ov = overrideSummary(file);
      $("previewSide").innerHTML = [
        ["预设", esc(presetName(preset)) + (ov.length ? ' <span class="printed-tag">已单独调整</span>' : "")],
        ["打印机", esc(preset.printer || "-")],
        ["纸张 / 方向", esc(preset.paper) + " · " + (ORIENT_TEXT[preset.orientation] || "纵向")],
        ["双面 / 颜色", (DUPLEX_TEXT[preset.duplex] || "单面") + " · " + (preset.color === "color" ? "彩色" : "黑白")],
        ["缩放", preset.fit === "actual" ? "原始尺寸" : "适应纸张"],
        ["页码", (preset.pageRange === "custom" ? "自定义 " + esc(preset.pageRangeText || "") :
          (RANGE_TEXT[preset.pageRange] || "全部页")) + "<br>" +
          '<button class="tiny" id="pvPrev">‹</button> ' + S.previewPage + ' / ' + (S.previewPages || "?") +
          ' <button class="tiny" id="pvNext">›</button>'],
      ].map((r) => '<div class="row"><b>' + r[0] + "</b>" + r[1] + "</div>").join("") +
        (ov.length ? '<div class="hint" style="margin-bottom:9px">本文件调整：' + esc(ov.join(" · ")) + "</div>" : "") +
        '<div class="hint">白色区域为纸张，灰色阴影为实际打印内容位置。演练或打印时按同样版面输出。</div>';
      const prev = $("pvPrev"), next = $("pvNext");
      if (prev) prev.onclick = () => { if (S.previewPage > 1) { S.previewPage--; loadPreview(file, preset); } };
      if (next) next.onclick = () => { if (S.previewPage < (S.previewPages || 1)) { S.previewPage++; loadPreview(file, preset); } };
    } catch (e) {
      canvas.innerHTML = '<div class="empty" style="padding:20px"><div>' + esc(e.message) + "</div></div>";
    }
  }

  /* ---------------- 默认目录 ---------------- */
  function dirButtonState() {
    const btn = $("btnDefaultDir");
    if (!btn) return;
    if (S.defaultDir) {
      btn.textContent = "📌 默认目录";
      btn.classList.add("on");
      btn.title = "默认目录：" + S.defaultDir + (S.autoLoadDir ? "\n启动时自动载入" : "\n(未开启自动载入)");
    } else {
      btn.textContent = "📌 默认目录";
      btn.classList.remove("on");
      btn.title = "设置一个默认目录，启动时自动载入里面的文件";
    }
    updateTabHint();
  }

  function openDirDialog() {
    $("dirPath").value = S.defaultDir || S.lastDir || "";
    $("dirAuto").checked = S.autoLoadDir !== false;
    $("dirDlg").showModal();
    setTimeout(() => $("dirPath").focus(), 30);
  }

  async function saveDirPrefs(path, auto) {
    try {
      const d = await post("/api/prefs", { defaultDir: path || "", autoLoadDir: !!auto });
      S.defaultDir = d.prefs.defaultDir || "";
      S.autoLoadDir = d.prefs.autoLoadDir !== false;
      dirButtonState();
      $("dirDlg").close();
      toast(S.defaultDir
        ? "默认目录：" + S.defaultDir + (S.autoLoadDir ? "（下次启动自动载入）" : "")
        : "已清除默认目录");
    } catch (e) { toast(e.message, true); }
  }

  async function autoLoadDefaultDir() {
    if (!S.defaultDir || !S.autoLoadDir || S.files.length) return false;
    // 有上次清单时先让用户决定，别自动塞一批文件进来
    if ((S.session && S.session.count) > 0) return false;
    try {
      const d = await post("/api/scan", { folder: S.defaultDir, recursive: false });
      if (d.error) { toast("默认目录无法载入：" + d.error, true); return false; }
      const files = d.files || [];
      if (!files.length) return false;
      addFiles(files, false);
      $("scanInfo").textContent = "默认目录：" + S.defaultDir;
      toast("已载入默认目录中的 " + files.length + " 个文件");
      return true;
    } catch (e) {
      toast("默认目录载入失败：" + e.message, true);
      return false;
    }
  }

  /* ---------------- 预设面板缩放 ---------------- */
  function applyPresetLayout() {
    const panel = $("presetsPanel");
    if (!panel) return;
    const collapsed = !!S.presetCollapsed;
    const w = Math.max(250, Math.min(580, parseInt(S.presetWidth, 10) || 372));
    panel.style.width = collapsed ? "42px" : w + "px";
    panel.classList.toggle("collapsed", collapsed);
    const sizer = $("presetSizer");
    if (sizer) sizer.style.display = collapsed ? "none" : "";
    const rail = $("presetRail");
    if (rail) rail.hidden = !collapsed;
    panel.classList.toggle("compact", !!S.presetCompact);
    const b = $("btnCompact");
    if (b) {
      b.textContent = S.presetCompact ? "标准" : "紧凑";
      b.classList.toggle("on", !!S.presetCompact);
      b.title = S.presetCompact
        ? "恢复标准显示（卡片带打印机与参数徽章）"
        : "紧凑显示：卡片变小，把空间让给文件列表";
    }
  }

  async function saveLayout() {
    try {
      await post("/api/prefs/layout", { presetWidth: S.presetWidth, presetCompact: S.presetCompact,
        presetCollapsed: !!S.presetCollapsed });
    } catch (e) { /* 忽略 */ }
  }

  function initPresetSizer() {
    const sizer = $("presetSizer");
    if (!sizer) return;
    let dragging = false;
    const move = (ev) => {
      if (!dragging) return;
      const main = $("mainWork");
      const right = (main ? main.getBoundingClientRect().right : window.innerWidth) - 14;
      S.presetWidth = Math.max(250, Math.min(580, Math.round(right - ev.clientX)));
      applyPresetLayout();
    };
    const up = () => {
      if (!dragging) return;
      dragging = false;
      document.body.classList.remove("resizing");
      saveLayout();
    };
    sizer.addEventListener("mousedown", (ev) => {
      ev.preventDefault();
      dragging = true;
      document.body.classList.add("resizing");
    });
    window.addEventListener("mousemove", move);
    window.addEventListener("mouseup", up);
    sizer.addEventListener("dblclick", () => {
      S.presetWidth = 372;
      applyPresetLayout();
      saveLayout();
      toast("预设面板宽度已复位");
    });
  }

  /* ---------------- 打印日志 ---------------- */
  function setHistBadge(n) {
    const c = $("histCount"), t = $("histTotal");
    if (c) c.textContent = n == null ? "0" : n;
    if (t) t.textContent = n == null ? "0" : n;
  }

  async function loadHistory() {
    try {
      const d = await get("/api/history");
      S.history = d.records || [];
      S.printed = d.printed || {};
      setHistBadge(S.history.length);
      renderHistory();
      renderFiles();
      updateTabHint();
    } catch (e) { toast(e.message, true); }
  }

  function updateTabHint() {
    const el = $("tabHint");
    if (!el) return;
    el.textContent = S.tab === "work"
      ? (S.defaultDir ? "默认目录：" + S.defaultDir : "")
      : "共 " + S.history.length + " 条记录 · 点「重新打印」可把文件放回工作台";
  }

  async function refreshPrintedMarks() {
    try {
      const d = await get("/api/history?marks=1");
      S.printed = d.printed || {};
      renderFiles();
    } catch (e) { /* 忽略 */ }
  }

  function histStatus(rec) {
    if (rec.dryRun) return '<span class="hist-badge dry">演练</span>';
    if (rec.phase === "cancelled") return '<span class="hist-badge warn">已取消</span>';
    if (rec.phase === "error") return '<span class="hist-badge bad">出错</span>';
    if (rec.failCount) return '<span class="hist-badge warn">部分失败</span>';
    return '<span class="hist-badge ok">已完成</span>';
  }

  function presetLine(p) {
    if (!p) return "（无预设信息）";
    if (p.name) return p.name;
    const bits = [
      p.paper || "",
      ORIENT_TEXT[p.orientation] || "纵向",
      { simplex: "单面", long: "双面长边", short: "双面短边" }[p.duplex] || "单面",
      p.color === "color" ? "彩色" : "黑白",
      (p.copies || 1) + "份",
    ];
    if (p.pageRange === "odd") bits.push("仅奇数页");
    if (p.pageRange === "even") bits.push("仅偶数页");
    return bits.filter(Boolean).join(" · ");
  }

  function presetDetail(p) {
    if (!p) return "";
    const bits = [
      p.name || "",
      p.paper || "",
      ORIENT_TEXT[p.orientation] || "纵向",
      { simplex: "单面", long: "双面长边", short: "双面短边" }[p.duplex] || "单面",
      p.color === "color" ? "彩色" : "黑白",
      (p.copies || 1) + " 份",
    ];
    if (p.pageRange === "odd") bits.push("仅奇数页");
    if (p.pageRange === "even") bits.push("仅偶数页");
    if (p.printer) bits.push(p.printer);
    return bits.filter(Boolean).join(" · ");
  }

  function histMatch(rec) {
    if (S.histFilter === "done" && (rec.dryRun || rec.phase !== "done" || rec.failCount)) return false;
    if (S.histFilter === "fail" && !rec.failCount && rec.phase === "done") return false;
    if (S.histFilter === "dry" && !rec.dryRun) return false;
    const kw = (S.histKeyword || "").trim().toLowerCase();
    if (!kw) return true;
    const hay = [
      presetLine(rec.preset), (rec.preset && rec.preset.printer) || "",
      (rec.files || []).map((f) => f.name).join(" "),
    ].join(" ").toLowerCase();
    return hay.indexOf(kw) >= 0;
  }

  function renderHistory() {
    const box = $("historyList");
    if (!S.history.length) {
      box.innerHTML = '<div class="empty"><div class="big">🗂</div>' +
        '<div class="empty-main">还没有打印记录</div>' +
        '<div class="empty-sub">打印一次之后，这里会留下时间、预设、打印机和每个文件的结果，可以直接点「重新打印」。</div></div>';
      return;
    }
    const items = S.history.filter(histMatch);
    if (!items.length) {
      box.innerHTML = '<div class="empty" style="min-height:140px">没有匹配的记录</div>';
      return;
    }
    box.innerHTML = items.map((rec) => {
      const open = S.histOpen.has(rec.id);
      const files = rec.files || [];
      const okPaths = files.filter((f) => f.ok).map((f) => f.path);
      const rows = files.map((f) => {
        const tag = f.ok
          ? '<span class="hi-ok">✓</span>'
          : '<span class="hi-bad" title="' + esc(f.error || "失败") + '">✗</span>';
        return '<div class="hf-row">' + tag +
          '<span class="hf-name" title="' + esc(f.path) + '">' + esc(f.name) + printedTag(f, true) + '</span>' +
          (f.presetName ? '<span class="hf-preset" title="这个文件用的预设">' + esc(f.presetName) + '</span>' : "") +
          '<span class="hf-dim">' + (f.pages || "-") + ' 页</span>' +
          '<span class="hf-dim">' + esc(f.sizeText || "") + '</span>' +
          '<button class="pc-btn" data-reprint-one="' + esc(f.path) + '" ' +
          (f.ok ? "" : 'disabled title="这个文件没有打印成功"') + '>重打这个</button>' +
          (f.error ? '<span class="hf-err" title="' + esc(f.error) + '">' + esc(f.error) + '</span>' : '') +
          '</div>';
      }).join("");
      return '<div class="hist-rec' + (open ? " open" : "") + '" data-id="' + esc(rec.id) + '">' +
        '<div class="hist-head" data-role="toggle">' +
        '<span class="hist-time">' + esc((rec.timeText || "").slice(5)) + '</span>' +
        histStatus(rec) +
        '<span class="hist-preset" title="' + esc(presetDetail(rec.preset)) + '">' + esc(presetLine(rec.preset)) + '</span>' +
        '<span class="hist-meta">' + (rec.fileCount || 0) + ' 个文件 · ' + (rec.pagesDone || 0) + '/' + (rec.totalPages || 0) + ' 页 · ' + (rec.elapsed || 0) + 's</span>' +
        '<span class="hist-printer" title="' + esc((rec.preset && rec.preset.printer) || "") + '">' + esc((rec.preset && rec.preset.printer) || "") + '</span>' +
        '<span class="hist-acts">' +
        '<button class="pc-btn" data-role="reprint" ' + (okPaths.length ? "" : "disabled") + '>重新打印</button>' +
        '<button class="pc-btn del" data-role="del" title="只删除这条记录">删</button>' +
        '</span>' +
        '<span class="hist-chev">' + (open ? "▾" : "▸") + '</span>' +
        '</div>' +
        '<div class="hist-files"' + (open ? "" : " hidden") + '>' + rows + '</div>' +
        '</div>';
    }).join("");

    box.querySelectorAll(".hist-rec").forEach((el) => {
      const rec = S.history.find((r) => r.id === el.dataset.id);
      if (!rec) return;
      el.querySelector('[data-role="toggle"]').addEventListener("click", (ev) => {
        if (ev.target.closest("button")) return;
        if (S.histOpen.has(rec.id)) S.histOpen.delete(rec.id); else S.histOpen.add(rec.id);
        renderHistory();
      });
      const rp = el.querySelector('[data-role="reprint"]');
      if (rp) rp.addEventListener("click", (ev) => {
        ev.stopPropagation();
        reprint(rec, null);
      });
      const del = el.querySelector('[data-role="del"]');
      if (del) del.addEventListener("click", async (ev) => {
        ev.stopPropagation();
        if (!confirm("删除这条打印记录？（不影响「已打印」之外的文件）")) return;
        try {
          const d = await post("/api/history/delete", { id: rec.id });
          S.history = d.records || [];
          S.printed = d.printed || {};
          setHistBadge(S.history.length);
          renderHistory();
          renderFiles();
          toast("记录已删除");
        } catch (e) { toast(e.message, true); }
      });
      el.querySelectorAll("[data-reprint-one]").forEach((b) => {
        b.addEventListener("click", (ev) => {
          ev.stopPropagation();
          reprint(rec, [b.dataset.reprintOne]);
        });
      });
    });
  }

  /* 把日志里的文件重新放回待打印列表并选中，直接走确认框 */
  async function reprint(rec, onlyPaths) {
    let paths = onlyPaths && onlyPaths.length
      ? onlyPaths.slice()
      : (rec.files || []).filter((f) => f.ok).map((f) => f.path);
    paths = paths.filter(Boolean);
    if (!paths.length) { toast("这条记录里没有可重新打印的文件", true); return; }
    if (STORE_LOCKED()) { toast("已有任务在进行中，稍后再试", true); return; }

    let info = [];
    try {
      const d = await post("/api/files", { paths, deep: true });
      info = d.files || [];
      const missing = (d.missing || []).length + info.filter((f) => f.exists === false).length;
      if (missing) toast(missing + " 个文件已不存在，已跳过", true);
    } catch (e) { toast(e.message, true); return; }
    if (!info.length) { toast("这些文件都不在了，可能已被清理", true); return; }

    addFiles(info, false);
    const set = new Set(info.map((f) => String(f.path).toLowerCase()));
    S.files.forEach((f) => { f.checked = set.has(String(f.path).toLowerCase()); });

    // 尽量还原原预设
    const p = rec.preset || {};
    let matched = p.id ? S.presets.find((x) => x.id === p.id) : null;
    if (!matched && p.name) matched = S.presets.find((x) => x.name === p.name);
    if (matched) {
      S.activeId = matched.id;
      renderPresets();
    } else {
      toast("原预设已不存在，改用当前选中的预设", true);
    }
    renderFiles();
    switchTab("work");
    askPrint();
  }

  /* ---------------- 标签页 ---------------- */
  function switchTab(name) {
    S.tab = name;
    document.querySelectorAll(".tab").forEach((b) => b.classList.toggle("on", b.dataset.tab === name));
    const work = name === "work";
    $("mainWork").hidden = !work;
    $("mainHistory").hidden = work;
    document.body.classList.toggle("tab-history", !work);
    updateTabHint();
    if (!work) loadHistory();
  }

  /* ---------------- 软件更新 ---------------- */
  const UPD = { data: null, download: null, poll: null, autoTimer: null };

  function updateInfo() {
    if (!S.update) {
      S.update = { configured: false, hasUpdate: false, latest: "", current: S.version || "",
                   autoCheck: true, lastCheck: 0, repo: "", hasToken: false };
    }
    return S.update;
  }

  function verLabel(v) {
    const s = String(v || "").trim();
    if (!s) return "—";
    return s.charAt(0).toLowerCase() === "v" ? s : "v" + s;
  }

  function sizeLabel(n) {
    n = Number(n || 0);
    if (!n) return "";
    const units = ["B", "KB", "MB", "GB"];
    let i = 0;
    while (n >= 1024 && i < units.length - 1) { n /= 1024; i += 1; }
    return (i === 0 ? Math.round(n) : n.toFixed(1)) + " " + units[i];
  }

  /* 顶栏那个版本胶囊：有新版就变琥珀色 */
  function paintVersionPill(u) {
    const info = u || updateInfo();
    const has = !!info.hasUpdate;
    $("btnVersion").classList.toggle("has-upd", has);
    $("updDot").hidden = !has;
    $("verText").textContent = has
      ? verLabel(info.latest) + " 可更新"
      : verLabel(info.current || S.version);
    $("btnVersion").title = has
      ? "发现新版本 " + verLabel(info.latest) + "，点这里查看并安装"
      : "检查更新 / 关于版本";
  }

  async function openUpdateDialog() {
    $("updCurrent").textContent = verLabel(S.version);
    $("updateDlg").showModal();
    $("updateDlg").focus();
    try {
      const d = await get("/api/update");
      S.update = Object.assign(updateInfo(), {
        repo: d.prefs.repo, hasToken: d.prefs.hasToken, autoCheck: d.prefs.autoCheck,
        configured: d.prefs.configured, current: d.prefs.current || S.version,
        lastCheck: d.prefs.lastCheck || 0,
      });
      UPD.download = d.download || null;
      if (d.last && d.last.hasUpdate) {
        S.update.hasUpdate = true;
        S.update.latest = d.last.latest || "";
      }
      paintVersionPill(S.update);
      renderUpdateDialog();
    } catch (e) { /* 拿不到偏好也让检查继续跑 */ }
    checkUpdate(false);
  }

  async function checkUpdate(force) {
    const dlg = $("updateDlg");
    if (dlg.open) {
      $("updState").className = "upd-state";
      $("updState").textContent = "正在检查…";
      $("updCheck").disabled = true;
    }
    try {
      const d = await post("/api/update/check", { force: !!force });
      UPD.data = d;
      S.update = Object.assign(updateInfo(), {
        configured: !!d.configured, hasUpdate: !!d.hasUpdate,
        latest: d.latest || "", current: d.current || S.version,
        lastCheck: d.checkedAt || 0, error: d.error || "",
      });
      if (d.prefs) {
        S.update.repo = d.prefs.repo;
        S.update.hasToken = d.prefs.hasToken;
        S.update.autoCheck = d.prefs.autoCheck;
        S.update.configured = d.prefs.configured;
      }
      paintVersionPill(S.update);
      if (dlg.open) renderUpdateDialog();
      if (d.hasUpdate && !dlg.open) {
        toast("发现新版本 " + verLabel(d.latest) + "，点右上角版本号查看");
      }
    } catch (e) {
      if (dlg.open) {
        $("updState").className = "upd-state err";
        $("updState").textContent = e.message;
      }
    } finally {
      $("updCheck").disabled = false;
    }
  }

  function renderUpdateDialog() {
    const d = UPD.data || {};
    const info = updateInfo();
    const dl = UPD.download || {};
    const ready = dl.state === "done" && (!d.latest || dl.version === d.latest);

    $("updCurrent").textContent = verLabel(S.version);
    $("updLatest").textContent = verLabel(d.latest || S.version);
    $("updLatest").classList.toggle("newer", !!d.hasUpdate);
    $("updHeadHint").textContent = d.source || "";

    $("updRepo").value = info.repo || "";
    $("updAuto").checked = info.autoCheck !== false;
    $("updAutoTop").checked = info.autoCheck !== false;
    $("updToken").placeholder = info.hasToken ? "已保存令牌（留空不改）" : "不填就不带认证";

    // 更新源已经配好（导出包预置了仓库）就不对用户露出设置区，只在没配时才显示
    const hasSource = !!String(info.repo || "").trim();
    $("updSettings").hidden = hasSource;
    if (!hasSource) $("updSettings").open = true;

    const state = $("updState");
    state.className = "upd-state";

    $("updNotesWrap").hidden = !d.hasUpdate;
    if (d.hasUpdate) {
      $("updNotes").textContent = (d.notes || "").trim() || "（这个版本没写更新说明）";
      $("updMeta").textContent = [d.date ? "发布于 " + d.date : "",
        d.asset && d.asset.size ? sizeLabel(d.asset.size) : ""].filter(Boolean).join(" · ");
    }

    $("updPage").hidden = !(d.hasUpdate && d.pageUrl);
    $("updSkip").hidden = !d.hasUpdate;

    const install = $("updInstall");
    const bar = $("updProgress");

    if (dl.state === "downloading") {
      state.textContent = "正在下载安装包…";
      bar.hidden = false;
      $("updBar").style.width = (dl.percent || 0) + "%";
      $("updProgText").textContent = (dl.receivedText || "") +
        (dl.totalText ? " / " + dl.totalText : "") + " · 后台下载，可以先关掉这个窗口";
      install.textContent = "下载中 " + (dl.percent || 0) + "%";
      install.disabled = true;
    } else if (ready) {
      state.className = "upd-state ok";
      state.textContent = "安装包已就绪，重启一下就是新版";
      bar.hidden = false;
      $("updBar").style.width = "100%";
      $("updProgText").textContent = sizeLabel(dl.total || dl.received) +
        " · 会先备份当前版本（PrintStation-prev.exe）再覆盖";
      install.textContent = "立即重启并安装";
      install.disabled = false;
    } else {
      bar.hidden = true;
      install.disabled = !d.hasUpdate;
      install.textContent = "下载并安装";
      if (dl.state === "error") {
        state.className = "upd-state err";
        state.textContent = "下载失败：" + (dl.error || "未知原因");
        install.textContent = "重新下载";
        install.disabled = !d.hasUpdate;
      } else if (!d.configured) {
        state.textContent = "还没设置更新源";
        $("updSettings").open = true;
      } else if (d.error) {
        state.className = "upd-state err";
        state.textContent = d.error;
      } else if (d.hasUpdate) {
        state.textContent = "发现新版本，发布 " + (d.date || "—");
      } else if (d.checkedText || d.checkedAt) {
        state.className = "upd-state ok";
        state.textContent = "已经是最新版本" + (d.checkedText ? " · 检查于 " + d.checkedText : "");
      } else {
        state.textContent = d.message || "点「检查更新」看看有没有新版";
      }
    }
  }

  async function startUpdateDownload() {
    const install = $("updInstall");
    install.disabled = true;
    install.textContent = "准备下载…";
    try {
      const d = await post("/api/update/download", {});
      UPD.download = d.progress || { state: "downloading", percent: 0 };
      renderUpdateDialog();
      startUpdatePoll();
    } catch (e) {
      toast(e.message, true);
      renderUpdateDialog();
    }
  }

  function startUpdatePoll() {
    stopUpdatePoll();
    UPD.poll = setInterval(async () => {
      try {
        const d = await get("/api/update");
        UPD.download = d.download || null;
        if ($("updateDlg").open) renderUpdateDialog();
        const st = (d.download || {}).state;
        if (st === "downloading") return;
        stopUpdatePoll();
        if (st === "done") {
          S.update.hasUpdate = true;
          paintVersionPill(S.update);
          toast("新版本已下载好，点右上角版本号一键安装");
        } else if (st === "error") {
          toast("下载失败：" + ((d.download || {}).error || "未知原因"), true);
        }
      } catch (e) { stopUpdatePoll(); }
    }, 800);
  }

  function stopUpdatePoll() {
    if (UPD.poll) { clearInterval(UPD.poll); UPD.poll = null; }
  }

  async function doUpdateInstall() {
    const install = $("updInstall");
    install.disabled = true;
    install.textContent = "正在安装…";
    $("updState").className = "upd-state";
    $("updState").textContent = "正在关闭并安装…";
    try {
      await post("/api/update/install", {});
      $("updState").textContent = "已交给安装脚本，软件正在退出…";
      $("updProgText").textContent =
        "新版第一次启动可能要几十秒（杀毒软件会先扫一遍），页面会自己接回来。";
      waitForRestart();
    } catch (e) {
      $("updState").className = "upd-state err";
      $("updState").textContent = e.message;
      install.disabled = false;
      install.textContent = "立即重启并安装";
    }
  }

  /* 服务退出后再起来，页面不能傻等固定秒数：一直探，探到就刷新 */
  async function waitForRestart() {
    const started = Date.now();
    let tries = 0;
    while (Date.now() - started < 150000) {
      await new Promise((r) => setTimeout(r, 2500));
      tries += 1;
      try {
        const r = await fetch("/api/state", { cache: "no-store" });
        if (r.ok) {
          const d = await r.json();
          if (d && d.ok) { location.reload(); return; }
        }
      } catch (e) { /* 还在重启 */ }
      if (tries % 4 === 0) {
        const secs = Math.round((Date.now() - started) / 1000);
        $("updProgText").textContent = "等待新版本启动… " + secs + " 秒";
      }
    }
    $("updProgText").textContent =
      "等了两分半还没连上：双击程序目录里的「批量打印工作台」即可，" +
      "上一版备份是 PrintStation-prev.exe。";
  }

  function onUpdatePrimary() {
    const d = UPD.data || {};
    const dl = UPD.download || {};
    if (dl.state === "done" && (!d.latest || dl.version === d.latest)) doUpdateInstall();
    else startUpdateDownload();
  }

  async function saveUpdatePrefs() {
    const body = { repo: $("updRepo").value.trim(), autoCheck: $("updAuto").checked };
    const tk = $("updToken").value.trim();
    if (tk) body.token = tk;
    try {
      const d = await post("/api/update/prefs", body);
      S.update = Object.assign(updateInfo(), {
        repo: d.prefs.repo, hasToken: d.prefs.hasToken, autoCheck: d.prefs.autoCheck,
        configured: d.prefs.configured,
      });
      $("updToken").value = "";
      $("updAutoTop").checked = d.prefs.autoCheck !== false;
      $("updSavedHint").textContent = "已保存：" + d.prefs.sourceHint;
      renderUpdateDialog();
      if (d.prefs.configured) checkUpdate(true);
    } catch (e) { toast(e.message, true); }
  }

  async function skipUpdateVersion() {
    const d = UPD.data || {};
    if (!d.latest) return;
    try {
      await post("/api/update/skip", { version: d.latest });
      d.hasUpdate = false;
      UPD.data.hasUpdate = false;
      S.update.hasUpdate = false;
      paintVersionPill(S.update);
      renderUpdateDialog();
      $("updState").textContent = "已跳过 " + verLabel(d.latest) + "，下个版本再提醒你";
    } catch (e) { toast(e.message, true); }
  }

  /* 启动后静默看一眼：自动检查开着、配了更新源、且距上次超过 6 小时 */
  function autoCheckUpdate() {
    const info = updateInfo();
    if (info.autoCheck === false || !info.configured) return;
    const last = Number(info.lastCheck || 0) * 1000;
    if (last && Date.now() - last < 6 * 3600 * 1000) return;
    clearTimeout(UPD.autoTimer);
    UPD.autoTimer = setTimeout(() => checkUpdate(false), 2200);
  }

  async function saveAutoCheck(on) {
    try {
      const d = await post("/api/update/prefs", { autoCheck: !!on });
      S.update = Object.assign(updateInfo(), { autoCheck: d.prefs.autoCheck });
      $("updAuto").checked = d.prefs.autoCheck !== false;
      $("updAutoTop").checked = d.prefs.autoCheck !== false;
      toast(d.prefs.autoCheck ? "已开启自动检查更新" : "已关闭自动检查更新");
      if (d.prefs.autoCheck) autoCheckUpdate();
    } catch (e) {
      toast(e.message, true);
      $("updAutoTop").checked = !on;
      $("updAuto").checked = !on;
    }
  }

  /* ---------------- 首次使用导引 ---------------- */
  function openGuide() {
    const dlg = $("guideDlg");
    if (!dlg) return;
    $("chkGuideNever").checked = true;
    if (!dlg.open) dlg.showModal();
    dlg.focus();
  }

  async function closeGuide() {
    const never = $("chkGuideNever").checked;
    if ($("guideDlg").open) $("guideDlg").close();
    if (never && !S.guideSeen) {
      S.guideSeen = true;
      try { await post("/api/prefs", { guideSeen: true }); } catch (e) { /* 忽略 */ }
    }
  }

  /* ---------------- 事件绑定 ---------------- */
  function bind() {
    initDropZone();
    initEmptyHint();

    // 软件更新
    $("btnVersion").onclick = openUpdateDialog;
    $("updClose").onclick = () => { $("updateDlg").close(); stopUpdatePoll(); };
    $("updCheck").onclick = () => checkUpdate(true);
    $("updInstall").onclick = onUpdatePrimary;
    $("updSave").onclick = saveUpdatePrefs;
    $("updAutoTop").onchange = () => saveAutoCheck($("updAutoTop").checked);
    $("updSkip").onclick = skipUpdateVersion;
    $("updPage").onclick = () => {
      const u = (UPD.data || {}).pageUrl;
      if (u) window.open(u, "_blank");
    };
    $("updToken").addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") { ev.preventDefault(); saveUpdatePrefs(); }
    });
    $("updRepo").addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") { ev.preventDefault(); saveUpdatePrefs(); }
    });

    // 标签页
    document.querySelectorAll(".tab").forEach((b) => {
      b.addEventListener("click", () => switchTab(b.dataset.tab));
    });

    // 默认目录
    $("btnDefaultDir").onclick = openDirDialog;
    $("dirCancel").onclick = () => $("dirDlg").close();
    $("dirSave").onclick = () => saveDirPrefs($("dirPath").value.trim(), $("dirAuto").checked);
    $("dirClear").onclick = () => saveDirPrefs("", $("dirAuto").checked);
    $("dirBrowse").onclick = () => openBrowser($("dirPath").value.trim() || S.lastDir || S.defaultDir || "",
      (p) => { $("dirPath").value = p; });
    $("dirPath").addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") { ev.preventDefault(); saveDirPrefs($("dirPath").value.trim(), $("dirAuto").checked); }
    });

    // 文件浏览器排序 / 刷新
    $("brSort").onchange = (ev) => { BR.sort.key = ev.target.value; renderBrowse(); };
    $("brRefresh").onclick = async () => {
      try {
        await loadBrowse(BR.path || "");
        toast(BR.path ? "已刷新当前目录" : "已刷新");
      } catch (e) { toast(e.message, true); }
    };
    $("brSortDir").onclick = () => {
      BR.sort.dir = BR.sort.dir > 0 ? -1 : 1;
      $("brSortDir").textContent = BR.sort.dir > 0 ? "↑" : "↓";
      $("brSortDir").title = BR.sort.dir > 0 ? "当前升序，点击改降序" : "当前降序，点击改升序";
      renderBrowse();
    };

    // 打印日志
    $("btnHistRefresh").onclick = () => loadHistory().then(() => toast("已刷新")).catch((e) => toast(e.message, true));
    $("histSearch").addEventListener("input", (ev) => { S.histKeyword = ev.target.value; renderHistory(); });
    $("histFilter").onchange = (ev) => { S.histFilter = ev.target.value; renderHistory(); };
    $("btnHistClear").onclick = async () => {
      if (!S.history.length) { toast("还没有记录"); return; }
      if (!confirm("清空全部 " + S.history.length + " 条打印日志？清空后「已打印」标记也会一起清掉。")) return;
      try {
        await post("/api/history/clear", {});
        S.history = [];
        S.printed = {};
        setHistBadge(0);
        renderHistory();
        renderFiles();
        toast("打印日志已清空");
      } catch (e) { toast(e.message, true); }
    };

    $("btnBrowse").onclick = () => openBrowser(S.lastDir || "");
    $("btnManual").onclick = () => {
      const z = $("manualZone");
      z.hidden = !z.hidden;
      if (!z.hidden) $("manualPaths").focus();
    };
    $("btnManualCancel").onclick = () => { $("manualZone").hidden = true; };
    $("btnManualAdd").onclick = manualAdd;

    $("brClose").onclick = closeBrowser;
    $("brUp").onclick = () => { if (BR.parent) loadBrowse(BR.parent); };
    $("brRoot").onclick = () => loadBrowse("");
    $("brGo").onclick = () => loadBrowse($("brPath").value.trim());
    $("brPath").addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") { ev.preventDefault(); loadBrowse($("brPath").value.trim()); }
    });
    $("brAddSelected").onclick = brAddSelected;
    $("brAddFolder").onclick = brAddFolder;

    // 解压预览
    $("arcCancel").onclick = () => $("archiveDlg").close();
    $("arcExtract").onclick = doExtract;
    $("arcAll").onchange = (ev) => {
      const on = ev.target.checked;
      ARC.entries.forEach((e) => {
        if (!e.printable) return;
        if (on) ARC.sel.add(e.name); else ARC.sel.delete(e.name);
      });
      renderArc();
    };
    $("arcSearch").addEventListener("input", (ev) => {
      ARC.keyword = ev.target.value;
      renderArc();
    });

    // 管理纸张
    $("btnPaperManage").onclick = openPaperManager;
    $("paperClose").onclick = () => $("paperDlg").close();
    $("paperSave").onclick = savePapers;
    $("paperSearch").addEventListener("input", (ev) => {
      PAPER.keyword = ev.target.value;
      renderPaperList();
    });
    function paperClearSearch() {
      PAPER.keyword = "";
      $("paperSearch").value = "";
    }
    $("paperPickAll").onclick = () => {
      paperClearSearch();
      PAPER.items.forEach((p) => PAPER.sel.add(p.name));
      renderPaperList();
    };
    $("paperPickNone").onclick = () => {
      paperClearSearch();
      PAPER.sel = new Set();
      renderPaperList();
    };
    $("paperPickCommon").onclick = () => {
      // 只留下 A 系列 / B 系列 / 常用办公尺寸
      paperClearSearch();
      const keep = /^(A[3-6]|B[4-6]|letter|legal|信纸|法律|16K|8K|发票|凭证|收据|票据|自定义)/i;
      PAPER.sel = new Set(PAPER.items.filter((p) => keep.test(p.name)).map((p) => p.name));
      renderPaperList();
    };
    $("paperReset").onclick = async () => {
      try {
        await post("/api/papers/prefs", { reset: true });
        S.paperCache[PAPER.printer] = null;
        PAPER.items = await loadPapers(PAPER.printer, true);
        PAPER.sel = new Set(PAPER.items.filter((p) => p.visible).map((p) => p.name));
        renderPaperList();
        toast("已恢复默认，记得点保存");
      } catch (e) { toast(e.message, true); }
    };

    $("btnQuit").onclick = async () => {
      if (!confirm("退出会停止本地打印服务，确定吗？")) return;
      try { await post("/api/quit", {}); } catch (e) { /* 服务关闭后请求会断，正常 */ }
      document.body.innerHTML = '<div style="padding:60px;text-align:center;font-size:15px;color:#667085">' +
        "本地服务已停止，可以直接关闭这个页面了。</div>";
    };

    $("btnReload").onclick = () => loadState().then(() => toast("已刷新")).catch((e) => toast(e.message, true));

    $("chkAll").onchange = (ev) => {
      S.files.forEach((f) => { f.checked = ev.target.checked; });
      renderFiles();
      saveSessionSoon();
    };
    $("chkRecursive").onchange = () => { if ($("scanInfo").textContent) rescan(); };
    $("btnRemove").onclick = () => {
      const n = selectedFiles().length;
      if (!n) { toast("没有选中的文件", true); return; }
      S.files = S.files.filter((f) => !f.checked);
      renderFiles();
      saveSessionSoon();
      toast("已移除 " + n + " 个文件");
    };
    $("btnClear").onclick = () => {
      S.files = [];
      $("scanInfo").textContent = "";
      renderFiles();
      saveSessionSoon();
    };
    $("btnRestore").onclick = restoreSession;
    $("btnCompact").onclick = () => {
      S.presetCompact = !S.presetCompact;
      applyPresetLayout();
      saveLayout();
      toast(S.presetCompact ? "预设面板已切换为紧凑显示" : "预设面板已恢复标准显示");
    };
    initPresetSizer();

    $("btnFold").onclick = () => {
      S.presetCollapsed = true;
      applyPresetLayout();
      saveLayout();
    };
    $("presetRail").onclick = () => {
      S.presetCollapsed = false;
      applyPresetLayout();
      saveLayout();
    };
    $("btnGuide").onclick = openGuide;
    $("btnGuideStart").onclick = closeGuide;
    $("btnNewPreset").onclick = () => openPresetDialog(null);
    $("btnSavePreset").onclick = savePreset;
    $("btnCancelPreset").onclick = () => $("presetDlg").close();
    $("btnDelPreset").onclick = () => {
      if (!S.draft || !S.draft.id) return;
      const id = S.draft.id;
      $("presetDlg").close();
      deletePreset(id);
    };
    $("fPrinter").onchange = async () => {
      refreshCapsHint();
      const name = $("fPrinter").value;
      $("fPaper").innerHTML = '<option value="">正在读取纸张…</option>';
      try { await loadPapers(name, true); } catch (e) { /* 忽略 */ }
      fillPaperOptions(S.draft ? S.draft.paper : "A4", name);
    };
    ["fOrientation", "fDuplex", "fColor"].forEach((id) => {
      $(id).addEventListener("click", (ev) => {
        const b = ev.target.closest("button[data-v]");
        if (!b) return;
        segSet(id, b.dataset.v);
      });
    });
    $("fPageRange").onchange = () => syncPageRangeBox("fPageRange", "fPageRangeBox");

    // 单文件调整对话框
    ["gOrientation", "gDuplex", "gColor"].forEach((id) => {
      $(id).addEventListener("click", (ev) => {
        const b = ev.target.closest("button[data-v]");
        if (!b) return;
        segSet(id, b.dataset.v);
      });
    });
    $("gPageRange").onchange = () => syncPageRangeBox("gPageRange", "gPageRangeBox");
    $("gSave").onclick = saveFileOverride;
    $("gCancel").onclick = () => $("fileDlg").close();
    $("gReset").onclick = resetFileOverride;

    $("btnPrint").onclick = askPrint;
    $("btnConfirmCancel").onclick = () => $("confirmDlg").close();
    $("btnConfirmGo").onclick = doPrint;

    $("btnPreview").onclick = openPreview;
    $("btnPreviewClose").onclick = () => $("previewDlg").close();

    $("btnCancelJob").onclick = async () => {
      try { await post("/api/job/cancel", {}); toast("已请求取消"); }
      catch (e) { toast(e.message, true); }
    };
    $("btnCloseJob").onclick = () => {
      stopJobTicker();
      $("jobOverlay").classList.remove("show");
      loadState().catch(() => {});
    };
    $("btnReport").onclick = async () => {
      try { const d = await post("/api/open-report", {}); toast("报告已打开：" + d.path); }
      catch (e) { toast(e.message, true); }
    };

    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape") {
        ["presetDlg", "confirmDlg", "previewDlg", "browserDlg", "archiveDlg", "paperDlg", "dirDlg",
         "updateDlg", "fileDlg", "guideDlg"].forEach((id) => {
          const d = $(id);
          if (d.open) d.close();
        });
      }
      if ((ev.ctrlKey || ev.metaKey) && ev.key === "Enter") askPrint();
    });
  }

  document.addEventListener("DOMContentLoaded", () => {
    bind();
    // 关窗口/切标签前把当前清单落盘（误关闭也能恢复）
    window.addEventListener("beforeunload", () => {
      try {
        if (!S.files.length && !S.sessionDirty) return;   // 还没恢复/没动过，别覆盖
        const files = S.files.map((f) => {
          const item = {
            path: f.path, checked: !!f.checked,
            displayName: f.displayName || "", presetId: f.presetId || "",
          };
          if (f.override) item.override = f.override;
          return item;
        });
        navigator.sendBeacon("/api/session", new Blob(
          [JSON.stringify({ files, activeId: S.activeId })],
          { type: "application/json" }));
      } catch (e) { /* 忽略 */ }
    });
    loadState().then(async () => {
      dirButtonState();
      const usedUrl = await applyUrlFolder();
      if (!usedUrl) await autoLoadDefaultDir();
      // 支持 ?tab=history 直接进日志页
      try {
        if (new URLSearchParams(location.search).get("tab") === "history") switchTab("history");
      } catch (e) { /* 忽略 */ }
      if (!S.guideSeen) setTimeout(openGuide, 500);
    }).catch((e) => toast("初始化失败：" + e.message, true));
  });

  /* 支持用 ?folder=D:\某目录 直接从链接带入来源 */
  async function applyUrlFolder() {
    let folder = "";
    try {
      folder = new URLSearchParams(location.search).get("folder") || "";
    } catch (e) { return false; }
    if (!folder) return false;
    try {
      const d = await post("/api/scan", { folder, recursive: true });
      addFiles(d.files, false);
      $("scanInfo").textContent = "来源：" + (d.folder || folder);
      if (d.error) toast(d.error, true);
      return true;
    } catch (e) { toast(e.message, true); return false; }
  }
})();
